import json
from collections import defaultdict
from datetime import timedelta
from typing import List
import logging

import redis
from celery import chain
from celery.exceptions import TaskError
from django.conf import settings
from django.utils import timezone

from api import operators
from api.authentication import issue_run_token
from api.serializers.job import SpiderJobCreateSerializer
from api.utils import (
    delete_stats_from_redis,
    project_owner,
    get_proxy_provider_envs,
    update_stats_from_redis,
)
from config.celery import app as celery_app
from config.job_manager import job_manager, spiderdata_db_client
from core.models import (
    DataStatus,
    Permission,
    Deploy,
    Project,
    ProxyProvider,
    Spider,
    SpiderCronJob,
    SpiderJob,
    UsageRecord,
)
from core.error_logs import (
    capture_job_error_reason,
    strip_blanks,
    write_job_logs_to_mongo,
    write_deploy_logs_to_mongo,
)
from core.metering.billing import emit_billing_usage_batch, emit_job_close_adjustment
from core.metering.gate import UsageRefused, check_job_may_start
from core.metering.hourly import record_hourly_metered_usage_batch
from core.metering.storage import record_hourly_storage_metered_usage_batch
from core.metering.ledger import (
    append_metered_usage_for_data_delete,
    append_metered_usage_for_job_close,
)
from core.tiers import get_tier_resources
from core.utils import parse_k8s_resource, parse_memory_to_mi

import redis
from kubernetes import client, config

WORKERS_CAPACITY_THRESHOLD = settings.WORKERS_CAPACITY_THRESHOLD

RUN_SPIDER_JOBS_LOCK_KEY = "estela:run_spider_jobs:lock"
RUN_SPIDER_JOBS_LOCK_TIMEOUT = 120


@celery_app.task
def run_spider_jobs():
    redis_client = redis.from_url(settings.REDIS_URL)

    if not redis_client.set(RUN_SPIDER_JOBS_LOCK_KEY, "1", nx=True, ex=RUN_SPIDER_JOBS_LOCK_TIMEOUT):
        logging.info("run_spider_jobs: previous execution still running, skipping")
        return

    try:
        jobs = list(SpiderJob.objects.filter(status=SpiderJob.IN_QUEUE_STATUS).order_by("created").select_related("spider__project")[
            : settings.RUN_JOBS_PER_LOT
        ])

        cluster = _get_cluster_resources()
        if cluster is None:
            return

        alloc_cpu, alloc_mem, used_cpu, used_mem = cluster

        active_jobs = list(SpiderJob.objects.filter(
            status__in=[SpiderJob.WAITING_STATUS, SpiderJob.RUNNING_STATUS]
        ).select_related("spider__project"))

        all_project_ids = {aj.spider.project_id for aj in active_jobs} | {job.spider.project_id for job in jobs}

        owner_info = {
            p.project_id: (p.user_id, p.user.profile.memory_quota)
            for p in Permission.objects.filter(
                project_id__in=all_project_ids,
                permission=Permission.OWNER_PERMISSION,
            ).select_related("user__profile")
        }

        # Soft-limit: the redis lock above prevents two run_spider_jobs from racing
        # with each other, but other code paths can dispatch jobs (e.g. POST /jobs/?sync=true,
        # manual celery tasks, shell scripts) without holding this lock. If they
        # dispatch between this snapshot read and the loop below, the quota check
        # can over-commit by a small amount until the next run.
        owner_mem_usage = defaultdict(float)
        for aj in active_jobs:
            if aj.spider.project_id in owner_info:
                owner_id, _ = owner_info[aj.spider.project_id]
                tier = get_tier_resources(aj.resource_tier)
                owner_mem_usage[owner_id] += parse_memory_to_mi(tier["mem_request"])

        dispatched = 0
        skipped = 0
        refused = 0
        for job in jobs:
            # The usage gate (ADR 0016), for every queued Job, ad hoc or scheduled: one refused
            # ends here, so it neither waits in the queue nor holds a place in the next lot.
            try:
                check_job_may_start(job.spider.project)
            except UsageRefused as refusal:
                _refuse_job(job, refusal)
                refused += 1
                continue

            tier = get_tier_resources(job.resource_tier)
            job_cpu = parse_k8s_resource(tier["cpu_request"])
            job_mem = parse_k8s_resource(tier["mem_request"])
            new_cpu = used_cpu + job_cpu
            new_mem = used_mem + job_mem

            if (alloc_cpu > 0 and (new_cpu / alloc_cpu) >= WORKERS_CAPACITY_THRESHOLD) or \
               (alloc_mem > 0 and (new_mem / alloc_mem) >= WORKERS_CAPACITY_THRESHOLD):
                skipped += 1
                continue

            owner_entry = owner_info.get(job.spider.project_id)
            if owner_entry is None:
                logging.warning(
                    "run_spider_jobs: project %s has no owner; skipping job %s",
                    job.spider.project_id, job.jid,
                )
                skipped += 1
                continue

            owner_id, quota = owner_entry
            job_mem_mi = parse_memory_to_mi(tier["mem_request"])
            if owner_mem_usage[owner_id] + job_mem_mi > quota:
                skipped += 1
                continue

            try:
                _dispatch_single_job(job)
                used_cpu = new_cpu
                used_mem = new_mem
                owner_mem_usage[owner_id] += job_mem_mi
                dispatched += 1
            except Exception as e:
                logging.error("run_spider_jobs: failed to dispatch job %s: %s", job.jid, e)

        if dispatched or skipped or refused:
            logging.info(
                "run_spider_jobs: dispatched %d, skipped %d, refused by billing %d "
                "(capacity %.0f%% CPU, %.0f%% MEM)",
                dispatched, skipped, refused,
                (used_cpu / alloc_cpu) * 100 if alloc_cpu > 0 else 0,
                (used_mem / alloc_mem) * 100 if alloc_mem > 0 else 0,
            )

    finally:
        redis_client.delete(RUN_SPIDER_JOBS_LOCK_KEY)


def _refuse_job(job, refusal):
    """A queued Job the usage gate refused: it never starts, and its log says why."""
    logging.info(
        "run_spider_jobs: job %s refused by the usage gate (%s)", job.jid, refusal.reason
    )
    job.status = SpiderJob.ERROR_STATUS
    job.save()
    try:
        write_job_logs_to_mongo(job, refusal.message)
    except Exception as e:
        logging.warning("run_spider_jobs: could not log the refusal of job %s: %s", job.jid, e)


def _dispatch_single_job(job):
    job_args = {arg.name: arg.value for arg in job.args.all()}
    job_env_vars = {env_var.name: env_var.value for env_var in job.env_vars.all()}

    proxy_name = job_env_vars.get("ESTELA_PROXY_NAME")
    if proxy_name:
        proxy_provider = ProxyProvider.objects.filter(name=proxy_name).first()
        if proxy_provider:
            proxy_env_vars = get_proxy_provider_envs(proxy_provider)
            job_env_vars.update(
                {env_var["name"]: env_var["value"] for env_var in proxy_env_vars}
            )

    collection = job.key
    unique = False
    if job.cronjob is not None and job.cronjob.unique_collection:
        collection = "scj{}".format(job.cronjob.key)
        unique = True

    owner = project_owner(job)
    token = issue_run_token(owner, job=job) if owner else None

    job_manager.create_job(
        job.name,
        job.key,
        collection,
        job.spider.name,
        job_args,
        job_env_vars,
        job.spider.project.container_image,
        auth_token=token,
        unique=unique,
        resource_tier=job.resource_tier,
    )

    job.status = SpiderJob.WAITING_STATUS
    job.save()


def _get_cluster_resources():
    try:
        config.load_incluster_config()
        v1 = client.CoreV1Api()

        dedicated = settings.DEDICATED_SPIDER_NODES == "True"
        spider_node_role = settings.SPIDER_NODE_ROLE

        if dedicated:
            nodes = v1.list_node(label_selector=f"role={spider_node_role}")
        else:
            nodes = v1.list_node()

        if not nodes.items:
            logging.warning("No worker nodes found")
            return None

        total_allocatable_mem = 0
        total_allocatable_cpu = 0
        total_requested_mem = 0
        total_requested_cpu = 0

        for node in nodes.items:
            allocatable = node.status.allocatable or {}
            total_allocatable_mem += parse_k8s_resource(allocatable.get("memory", "0"))
            total_allocatable_cpu += parse_k8s_resource(allocatable.get("cpu", "0"))

            for phase in ("Running", "Pending"):
                pods = v1.list_pod_for_all_namespaces(
                    field_selector=f"spec.nodeName={node.metadata.name},status.phase={phase}"
                )
                for pod in pods.items:
                    for container in pod.spec.containers:
                        requests = (container.resources.requests or {}) if container.resources else {}
                        total_requested_mem += parse_k8s_resource(requests.get("memory", "0"))
                        total_requested_cpu += parse_k8s_resource(requests.get("cpu", "0"))

        pending_pods = v1.list_pod_for_all_namespaces(
            field_selector="status.phase=Pending"
        )
        for pod in pending_pods.items:
            if pod.spec.node_name:
                continue
            if dedicated:
                node_selector = pod.spec.node_selector or {}
                if node_selector.get("role") != spider_node_role:
                    continue
            for container in pod.spec.containers:
                requests = (container.resources.requests or {}) if container.resources else {}
                total_requested_mem += parse_k8s_resource(requests.get("memory", "0"))
                total_requested_cpu += parse_k8s_resource(requests.get("cpu", "0"))

        return (total_allocatable_cpu, total_allocatable_mem, total_requested_cpu, total_requested_mem)
    except Exception as e:
        logging.error("Failed to get cluster resources: %s", e)
        return None


def delete_data(pid, sid, jid, data_type):
    if not spiderdata_db_client.get_connection():
        return False
    job = SpiderJob.objects.get(jid=jid)
    if (
        job.cronjob is not None
        and job.cronjob.unique_collection
        and data_type == "items"
    ):
        job_collection_name = "{}-scj{}-job_{}".format(sid, job.cronjob.cjid, data_type)
    else:
        job_collection_name = "{}-{}-job_{}".format(sid, jid, data_type)

    spiderdata_db_client.delete_dataset_data(pid, job_collection_name)


@celery_app.task(name="core.tasks.launch_job")
def launch_job(sid_, data_, data_expiry_days=None, token=None):
    spider = Spider.objects.get(sid=sid_)

    # A scheduled run reads its cron job as it is now, not the copy that was
    # stored in the periodic task when the cron job was created: so editing a
    # cron job's arguments, tags, data retention or tier reaches its next runs.
    cjid = data_.get("cronjob")
    cronjob = SpiderCronJob.objects.filter(cjid=cjid).first() if cjid else None
    if cronjob:
        data_["args"] = [
            {"name": arg.name, "value": arg.value} for arg in cronjob.cargs.all()
        ]
        data_["tags"] = [{"name": tag.name} for tag in cronjob.ctags.all()]
        data_["resource_tier"] = cronjob.resource_tier
        if cronjob.data_status == DataStatus.PERSISTENT_STATUS:
            data_expiry_days = None
        else:
            data_expiry_days = cronjob.data_expiry_days or 1

    if data_expiry_days is None:
        data_["data_status"] = DataStatus.PERSISTENT_STATUS
    else:
        data_["data_status"] = DataStatus.PENDING_STATUS

    resource_tier = data_.pop("resource_tier", None)

    if cronjob:
        cronjob_env_vars = {
            ev.name: {"name": ev.name, "value": ev.value, "masked": ev.masked}
            for ev in cronjob.cenv_vars.all()
        }
        extra_env_vars = {ev["name"]: ev for ev in data_.get("env_vars", [])}
        cronjob_env_vars.update(extra_env_vars)
        data_["env_vars"] = list(cronjob_env_vars.values())

    serializer = SpiderJobCreateSerializer(data=data_)
    serializer.is_valid(raise_exception=True)

    save_kwargs = {
        "spider": spider,
        "status": SpiderJob.IN_QUEUE_STATUS,
        "data_expiry_days": data_expiry_days,
    }
    if resource_tier:
        save_kwargs["resource_tier"] = resource_tier

    serializer.save(**save_kwargs)


@celery_app.task(name="core.tasks.check_and_update_job_status_errors", soft_time_limit=50)
def check_and_update_job_status_errors():
    candidate_statuses = [SpiderJob.WAITING_STATUS, SpiderJob.RUNNING_STATUS]
    jobs = SpiderJob.objects.filter(status__in=candidate_statuses)[
        : settings.CHECK_JOB_ERRORS_BATCH_SIZE
    ]
    redis_conn = redis.from_url(settings.REDIS_URL)

    for job in jobs:
        job_status = job_manager.read_job_status(job.name)
        is_waiting = job.status == SpiderJob.WAITING_STATUS
        dead = job_status is None or (
            job_status.active is None
            and job_status.succeeded is None
            and (is_waiting or job_status.failed is not None)
        )
        if dead:
            try:
                update_stats_from_redis(job, save_to_database=True)
                delete_stats_from_redis(job)
            except Exception:
                pass
            error_logs = capture_job_error_reason(job)
            job.status = SpiderJob.ERROR_STATUS
            job.save()
            write_job_logs_to_mongo(job, error_logs)
        elif (
            is_waiting
            and job_status.active
            and redis_conn.exists(f"scrapy_stats_{job.key}")
        ):
            # The spider is writing stats, so its RUNNING report to the API was lost.
            # Filter on WAITING so a report that lands meanwhile is not overwritten.
            SpiderJob.objects.filter(
                jid=job.jid, status=SpiderJob.WAITING_STATUS
            ).update(status=SpiderJob.RUNNING_STATUS)



@celery_app.task(name="core.tasks.check_and_update_deploy_status_errors", soft_time_limit=50)
def check_and_update_deploy_status_errors():
    recent_cutoff = timezone.now() - timedelta(seconds=120)
    deploys = Deploy.objects.filter(
        status=Deploy.BUILDING_STATUS,
        created__lt=recent_cutoff,
    )[: settings.CHECK_JOB_ERRORS_BATCH_SIZE]

    has_mongo = spiderdata_db_client.get_connection()

    for deploy in deploys:
        try:
            job_name = f"deploy-project-{deploy.did}"
            job_status = job_manager.read_job_status(job_name)
            dead = job_status is None or (
                job_status.active is None
                and job_status.succeeded is None
                and job_status.failed is not None
            )
            if not dead:
                continue
            if has_mongo:
                build_logs = job_manager.read_build_logs(job_name) or {}
                parts = []
                for label, key in (
                    ("Downloader", "project-downloader"),
                    ("Build", "kaniko-builder"),
                    ("Deploy", "spider-status"),
                ):
                    excerpt = strip_blanks(build_logs.get(key))
                    if excerpt:
                        parts.append(f"=== {label} ===\n{excerpt}")
                combined = "\n\n".join(parts) or None
                write_deploy_logs_to_mongo(deploy, combined)
            deploy.status = Deploy.FAILURE_STATUS
            deploy.save()
        except Exception as e:
            logging.error("check_and_update_deploy_status_errors: failed for deploy %s: %s", deploy.did, e)


@celery_app.task(
    max_retries=None,
    autoretry_for=(TaskError,),
    retry_kwargs={"max_retries": None, "countdown": 600},
)
def record_project_usage_after_data_delete(project_id, job_id):
    if not spiderdata_db_client.get_connection():
        raise TaskError("Could not get a connection to the database.")

    project = Project.objects.get(pid=project_id)
    items_data_size = spiderdata_db_client.get_database_size(str(project.pid), "items")
    requests_data_size = spiderdata_db_client.get_database_size(
        str(project.pid), "requests"
    )
    logs_data_size = spiderdata_db_client.get_database_size(str(project.pid), "logs")

    new_usage_record = UsageRecord.objects.filter(project=project).first()
    new_usage_record.pk = None
    new_usage_record._state.adding = True

    job = SpiderJob.objects.get(jid=job_id)
    new_usage_record.item_count -= job.item_count
    new_usage_record.request_count -= job.request_count

    job_item_data_size = new_usage_record.items_data_size - items_data_size
    job_request_data_size = new_usage_record.requests_data_size - requests_data_size
    job_logs_data_size = new_usage_record.logs_data_size - logs_data_size

    new_usage_record.items_data_size = items_data_size
    new_usage_record.requests_data_size = requests_data_size
    new_usage_record.logs_data_size = logs_data_size
    new_usage_record.save()

    append_metered_usage_for_data_delete(job, project)

    return json.dumps(
        {
            "job_id": job_id,
            "job_item_data_size": job_item_data_size,
            "job_request_data_size": job_request_data_size,
            "job_logs_data_size": job_logs_data_size,
            "action": "delete",
        }
    )


@celery_app.task()
def delete_job_data(job_key):
    jid, sid, pid = job_key.split(".")
    for data_type in ["items", "requests", "logs"]:
        delete_data(pid, sid, jid, data_type)
    SpiderJob.objects.filter(jid=jid).update(data_status=DataStatus.DELETED_STATUS)
    record_project_usage_after_data_delete(pid, int(jid))


@celery_app.task(name="core.tasks.delete_expired_jobs_data")
def delete_expired_jobs_data():
    pending_data_delete_jobs = SpiderJob.objects.filter(
        data_status=DataStatus.PENDING_STATUS,
        status__in=[SpiderJob.COMPLETED_STATUS, SpiderJob.STOPPED_STATUS],
    )

    for job in pending_data_delete_jobs:
        if job.created < timezone.now() - timedelta(days=job.data_expiry_days):
            delete_job_data.s(job.key).delay()


@celery_app.task(
    max_retries=None,
    autoretry_for=(TaskError,),
    retry_kwargs={"max_retries": None, "countdown": 600},
)
def record_project_usage_after_job_event(job_id):
    if not spiderdata_db_client.get_connection():
        raise TaskError("Could not get a connection to the database.")

    job = SpiderJob.objects.get(jid=job_id)
    project = job.spider.project
    if job.cronjob is not None and job.cronjob.unique_collection:
        items_collection_name = "{}-scj{}-job_items".format(
            job.spider.sid, job.cronjob.cjid
        )
        items_data_size = spiderdata_db_client.get_database_size(
            str(project.pid), "items"
        )
        unique_collection = True
    else:
        items_collection_name = "{}-{}-job_items".format(job.spider.sid, job.jid)
        items_data_size = spiderdata_db_client.get_dataset_size(
            str(project.pid), items_collection_name
        )
        unique_collection = False
    requests_collection_name = "{}-{}-job_requests".format(job.spider.sid, job.jid)
    requests_data_size = spiderdata_db_client.get_dataset_size(
        str(project.pid), requests_collection_name
    )
    logs_collection_name = "{}-{}-job_logs".format(job.spider.sid, job.jid)
    logs_data_size = spiderdata_db_client.get_dataset_size(
        str(project.pid), logs_collection_name
    )
    # Tracking Proxy Usage
    proxy_details = {}
    for proxy_name, proxy_usage_name in settings.PROXY_PROVIDERS_TO_TRACK:
        proxy_usage_data = json.loads(job.proxy_usage_data)
        proxy_details.update(
            {
                proxy_usage_name: proxy_usage_data["bytes"]
                if proxy_name in proxy_usage_data.get("proxy_name")
                else 0,
            }
        )

    updated_values = {
        "processing_time": job.lifespan,
        "network_usage": job.total_response_bytes,
        "item_count": job.item_count,
        "request_count": job.request_count,
        "requests_data_size": requests_data_size,
        "logs_data_size": logs_data_size,
        **proxy_details,
    }
    last_usage_record = UsageRecord.objects.filter(project=project).first()
    if last_usage_record:
        for field in updated_values.keys():
            updated_values[field] += getattr(last_usage_record, field)
    else:
        last_usage_record = UsageRecord()
        last_usage_record.items_data_size = 0

    new_items_data_size = (
        items_data_size
        if unique_collection
        else last_usage_record.items_data_size + items_data_size
    )

    job_item_data_size = (
        items_data_size - last_usage_record.items_data_size
        if unique_collection
        else items_data_size
    )

    usage_record = UsageRecord.objects.create(
        project=project,
        items_data_size=new_items_data_size,
        **updated_values,
    )

    append_metered_usage_for_job_close(job, project)

    return json.dumps(
        {
            "spider_id": job.spider.sid,
            "job_id": job_id,
            "job_item_data_size": job_item_data_size,
            "job_request_data_size": requests_data_size,
            "job_logs_data_size": logs_data_size,
            "action": "add",
        }
    )


@celery_app.task(
    max_retries=None,
    autoretry_for=(TaskError,),
    retry_kwargs={"max_retries": None, "countdown": 60},
)
def record_job_coverage_event(job_id):
    if not spiderdata_db_client.get_connection():
        raise TaskError("Could not get a connection to the database.")
    job = SpiderJob.objects.get(jid=job_id)
    pid = job.spider.project.pid
    sid = job.spider.sid
    items_collection_name = f"{sid}-{job.jid}-job_items"
    items: List[dict] = spiderdata_db_client.get_all_dataset_data(
        str(pid), items_collection_name
    )
    total_items = len(items)
    if total_items > 0:
        coverage = {}
        field_counts = defaultdict(int)

        for item in items:
            for k, v in item.items():
                field_counts[k] += 1 if v is not None or v else 0

        for field, count in field_counts.items():
            coverage[f"{field}_field_count"] = count
            coverage[f"{field}_coverage"] = 100 * (count / total_items)

        scraped_fields_count = sum(field_counts.values())
        coverage["total_items"] = total_items
        coverage["total_items_coverage"] = 100 * (
            scraped_fields_count / (total_items * len(field_counts))
        )

        job_stats_id = f"{sid}-{job.jid}-job_stats"
        if not spiderdata_db_client.update_document(
            str(pid), "job_stats", job_stats_id, {"coverage": coverage}
        ):
            raise TaskError("Could not add the coverage stat to the job.")


@celery_app.task(name="core.tasks.record_hourly_metered_usage")
def record_hourly_metered_usage():
    record_hourly_metered_usage_batch()


@celery_app.task(name="core.tasks.record_hourly_storage_metered_usage")
def record_hourly_storage_metered_usage():
    record_hourly_storage_metered_usage_batch()


@celery_app.task(name="core.tasks.sync_operators")
def sync_operators():
    operators.sync_operators()


@celery_app.task(name="core.tasks.emit_billing_usage")
def emit_billing_usage():
    emit_billing_usage_batch()


@celery_app.task(
    name="core.tasks.emit_billing_job_close",
    autoretry_for=(redis.RedisError,),
    retry_kwargs={"max_retries": 10, "countdown": 60},
)
def emit_billing_job_close(job_id):
    """What the job used after its last 5-minute slice, as one ADJUSTMENT (billing.py)."""
    job = SpiderJob.objects.select_related("spider__project").get(jid=job_id)
    emit_job_close_adjustment(job)


def get_chain_to_process_usage_data(after_delete=False, project_id=None, job_id=None):
    list_of_process_functions = []
    for external_app in settings.DJANGO_EXTERNAL_APPS:
        module = __import__(f"{external_app}.tasks", fromlist=["tasks"])
        process_usage_data = getattr(module, "process_usage_data", None)
        if process_usage_data:
            list_of_process_functions.append(process_usage_data.s())

    if after_delete:
        process_chain = chain(
            record_project_usage_after_data_delete.s(project_id, job_id),
            *list_of_process_functions,
        )
    else:
        process_chain = chain(
            record_project_usage_after_job_event.s(job_id),
            *list_of_process_functions,
        )

    return process_chain


@celery_app.task(name="core.tasks.update_mongodb_insertion_progress")
def update_mongodb_insertion_progress():
    """
    Updates the database insertion progress for completed spider jobs.
    Tracks stalled jobs and excludes them after multiple cycles with no progress.
    """
    
    # Verify MongoDB connection
    if not spiderdata_db_client.get_connection():
        logging.error("Failed to connect to MongoDB - skipping progress updates")
        return
        
    # Process a batch of jobs
    batch_size = getattr(settings, 'UPDATE_MONGODB_INSERTION_BATCH_SIZE', 100)
    stall_threshold = getattr(settings, 'MONGODB_MAX_STALLED_CYCLES', 100)
    redis_client = redis.from_url(settings.REDIS_URL)
    
    jobs = SpiderJob.objects.filter(
        status=SpiderJob.COMPLETED_STATUS, 
        database_insertion_progress__lt=100,
        exclude_from_insertion_updates=False
    ).order_by('created')[:batch_size]
    
    job_count = jobs.count()
    if job_count == 0:
        return
        
    logging.info(f"Processing {job_count} jobs for MongoDB insertion progress")
    
    for job in jobs:
        stall_key = f"estela:stalled:{job.jid}"
        
        # Handle zero-item jobs
        if job.item_count == 0:
            SpiderJob.objects.filter(pk=job.pk).update(database_insertion_progress=100)
            continue
            
        try:
            # Get MongoDB document count
            collection = f"{job.spider.sid}-{job.jid}-job_items"
            count = spiderdata_db_client.get_estimated_item_count(
                str(job.spider.project.pid), collection
            )
            
            # Calculate progress
            new_progress = min(100, (count / job.item_count) * 100)
            # new_progress >= 100 first: a final batch under 0.1% of item_count never clears the delta
            progress_changed = new_progress >= 100 or abs(new_progress - job.database_insertion_progress) > 0.1
            
            if progress_changed:
                # Progress changed - update DB and reset stall counter
                SpiderJob.objects.filter(pk=job.pk).update(database_insertion_progress=new_progress)
                redis_client.delete(stall_key)
            else:
                # Progress stalled - increment counter
                stall_count = redis_client.incr(stall_key)
                
                # Exclude job if stalled too long
                if stall_count >= stall_threshold:
                    SpiderJob.objects.filter(pk=job.pk).update(exclude_from_insertion_updates=True)
                    redis_client.delete(stall_key)
                    logging.info(f"Job {job.jid} excluded after {stall_count} cycles with no progress")
        except Exception as e:
            logging.error(f"Error updating progress for job {job.jid}: {str(e)}")

    logging.info(f"Completed MongoDB insertion progress updates")
