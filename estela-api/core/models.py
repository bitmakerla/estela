import uuid
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone

from config.job_manager import job_manager
from core.tiers import DEFAULT_TIER, TIER_CHOICES
from estela_resources import ResourceKind, ResourcePhase


class DataStatus:
    PERSISTENT_STATUS = "PERSISTENT"
    DELETED_STATUS = "DELETED"
    PENDING_STATUS = "PENDING"

    HIGH_LEVEL_OPTIONS = [
        (PERSISTENT_STATUS, "Persistent"),
        (PENDING_STATUS, "Pending"),
    ]
    JOB_LEVEL_OPTIONS = HIGH_LEVEL_OPTIONS + [(DELETED_STATUS, "Deleted")]


class Project(models.Model):
    SCRAPY = "SCRAPY"
    REQUESTS = "REQUESTS"
    FRAMEWORK_CHOICES = [
        (SCRAPY, "Scrapy"),
        (REQUESTS, "Requests"),
    ]
    NOT_SPECIFIED = "NOT SPECIFIED"
    E_COMMERCE = "E-COMMERCE"
    LOGISTICS = "LOGISTICS"
    FINANCE = "FINANCE"
    EDUCATIONAL = "EDUCATIONAL"
    TECHNOLOGY = "TECHNOLOGY"
    OTHER_CATEGORY = "OTHER_CATEGORY"
    CATEGORY_OPTIONS = [
        (NOT_SPECIFIED, "Not specified"),
        (E_COMMERCE, "E-commerce"),
        (LOGISTICS, "Logistics"),
        (FINANCE, "Finance"),
        (EDUCATIONAL, "Educational"),
        (TECHNOLOGY, "Technology"),
        (OTHER_CATEGORY, "Other category"),
    ]
    PERSISTENT_STATUS = "PERSISTENT"
    PENDING_STATUS = "PENDING"
    pid = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=1000)
    pid = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
        help_text="A UUID identifying this project.",
    )
    name = models.CharField(max_length=1000, help_text="Project's name.")
    category = models.CharField(
        max_length=30,
        choices=CATEGORY_OPTIONS,
        default=OTHER_CATEGORY,
        help_text="Project's category.",
    )
    users = models.ManyToManyField(
        User, through="Permission", help_text="Users with permissions on this project."
    )
    framework = models.CharField(
        max_length=20,
        choices=FRAMEWORK_CHOICES,
        default=SCRAPY,
        help_text="Project's framework.",
    )
    data_status = models.CharField(
        max_length=20,
        choices=DataStatus.HIGH_LEVEL_OPTIONS,
        default=DataStatus.PERSISTENT_STATUS,
        help_text="Data status.",
    )
    data_expiry_days = models.PositiveSmallIntegerField(
        default=1, help_text="Days before data is deleted."
    )
    deleted = models.BooleanField(
        default=False, help_text="Whether the project was deleted."
    )
    created = models.DateTimeField(
        auto_now_add=True, help_text="Project creation date.", null=True
    )
    last_modified = models.DateTimeField(
        null=True, help_text="Date of last activity (deploy or job)."
    )
    billing_account_id = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text="The paying Org's billing account (acct_...). Usage is emitted to billing only when set.",
    )
    owner_org_id = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        default=None,
        help_text="The Org that owns the Project, at the identity provider. Set at creation, never moved.",
    )
    pending_owner_email = models.EmailField(
        null=True,
        blank=True,
        default=None,
        help_text="A User of the owner Org who owns the Project from their first sign-in; "
        "until then the Operator who created it does.",
    )

    class Meta:
        ordering = ["name"]

    @property
    def container_image(self):
        """Get the production container image for this project."""
        return self.get_production_image()
    
    def get_candidate_image(self):
        """Get the candidate container image for builds."""
        parsed_container_host = urlparse(settings.REGISTRY_HOST)

        # In local mode, don't use _candidate suffix (build directly as production)
        if settings.CREDENTIALS == 'local':
            suffix = ""
        else:
            suffix = "_candidate"

        return "{}/{}:estela_{}{}".format(
            parsed_container_host.netloc or settings.REGISTRY_HOST,
            settings.REPOSITORY_NAME,
            self.pid,
            suffix,
        )
    
    def get_production_image(self):
        """Get the production container image (same as container_image but explicit)."""
        parsed_container_host = urlparse(settings.REGISTRY_HOST)
        return "{}/{}:estela_{}".format(
            parsed_container_host.netloc or settings.REGISTRY_HOST,
            settings.REPOSITORY_NAME,
            self.pid,
        )


class Permission(models.Model):
    OWNER_PERMISSION = "OWNER"
    ADMIN_PERMISSION = "ADMIN"
    DEVELOPER_PERMISSION = "DEVELOPER"
    VIEWER_PERMISSION = "VIEWER"
    PERMISSIONS_OPTIONS = [
        (OWNER_PERMISSION, "Owner"),
        (ADMIN_PERMISSION, "Admin"),
        (DEVELOPER_PERMISSION, "Developer"),
        (VIEWER_PERMISSION, "Viewer"),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, help_text="User.")
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, help_text="Project UUID."
    )
    permission = models.CharField(
        max_length=16,
        choices=PERMISSIONS_OPTIONS,
        default=VIEWER_PERMISSION,
        help_text="Permission on this project.",
    )


class UserProfile(models.Model):
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="profile", help_text="User."
    )
    memory_quota = models.PositiveIntegerField(
        default=settings.DEFAULT_USER_MEMORY_QUOTA,
        help_text="Maximum total memory this user can consume across all running jobs in all their projects.",
    )
    # The identity provider's subject claim: stable, unique, never reused for another person.
    # It is the join key across products and billing. Email would have been the obvious key
    # and is the wrong one: people change theirs, and addresses get reused.
    # NULL for an account that has not been linked to the provider yet.
    oidc_sub = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True,
        default=None,
        help_text="Subject claim from the identity provider.",
    )
    # The User's own Org at the identity provider, from the token (OIDC_ORG_CLAIM). A User belongs
    # to one Org for life (ADR 0005 in bitmaker-cloud-openmeter), so it is set once. What a
    # Project's owner Org is checked against (ADR 0018).
    idp_org_id = models.CharField(
        max_length=255,
        null=True,
        blank=True,
        default=None,
        help_text="The user's own Org at the identity provider.",
    )
    # Bitmaker's id for this person (usr_...), minted by the Account Registry on first sight (ADR
    # 0017). What billing history and usage events record, never the provider's sub.
    bitmaker_user_id = models.CharField(
        max_length=30,
        unique=True,
        null=True,
        blank=True,
        default=None,
        help_text="Bitmaker's User id (usr_...), from the Account Registry.",
    )
    # What is known of this User with no token of theirs at hand: what others may grant them (a
    # role in another Org's Project), and whether their API key with the operator scope acts as
    # one. Set at sign-in and by api.operators.sync_operators; a signed-in request still goes by
    # its own token's roles (api/operators.py).
    # Nullable on purpose: Django drops a column's default after adding it, and staging's
    # database is shared with estela images that do not know this field. NOT NULL would stop
    # them creating any user; NULL reads as not an Operator.
    is_operator = models.BooleanField(
        null=True,
        default=False,
        help_text="Held estela.operator in Bitmaker's Org at their last sign-in.",
    )


class ApiKey(models.Model):
    """A revocable credential a user issues for a program. Only the hash is stored."""

    KEY_PREFIX = "estela_"
    PREFIX_LENGTH = len(KEY_PREFIX) + 12

    DATA_SCOPE = "data"
    RUN_SCOPE = "run"
    MANAGE_SCOPE = "manage"
    # Lets an Operator's key see and work in every Project, as far as its other scopes allow, and
    # only while its owner still is one (api.operators.sync_operators).
    OPERATOR_SCOPE = "operator"
    SCOPES = [DATA_SCOPE, RUN_SCOPE, MANAGE_SCOPE, OPERATOR_SCOPE]

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="api_keys", help_text="Owner."
    )
    name = models.CharField(max_length=100, help_text="What this key is used for.")
    prefix = models.CharField(
        max_length=32, help_text="Leading fragment, shown so keys can be told apart."
    )
    key_hash = models.CharField(
        max_length=64, unique=True, help_text="SHA-256 of the key."
    )
    scopes = models.JSONField(
        default=list, help_text="Extra permissions. Empty means read-only."
    )
    created = models.DateTimeField(auto_now_add=True, help_text="Creation date.")
    last_used_at = models.DateTimeField(
        null=True, blank=True, help_text="Last time this key authenticated a request."
    )
    revoked_at = models.DateTimeField(
        null=True, blank=True, help_text="Revocation date. Null while usable."
    )
    expires_at = models.DateTimeField(
        null=True, blank=True, help_text="Expiry date. Null only for keys issued before expiry existed."
    )

    class Meta:
        ordering = ["-created"]

    @property
    def revoked(self):
        return self.revoked_at is not None

    @property
    def expired(self):
        return self.expires_at is not None and self.expires_at <= timezone.now()

    def has_scope(self, scope):
        return scope in self.scopes


class Spider(models.Model):
    sid = models.AutoField(
        primary_key=True, help_text="A unique integer value identifying this spider."
    )
    name = models.CharField(max_length=1000, help_text="Spider's name.")
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="spiders",
        help_text="Project UUID.",
    )
    data_status = models.CharField(
        max_length=20,
        choices=DataStatus.HIGH_LEVEL_OPTIONS,
        default=DataStatus.PERSISTENT_STATUS,
        help_text="Data status.",
    )
    data_expiry_days = models.PositiveSmallIntegerField(
        default=1, help_text="Days before data is deleted."
    )
    deleted = models.BooleanField(
        default=False, help_text="True if the spider has been deleted."
    )

    @property
    def last_modified(self):
        """Get the most recent activity date of this spider.
        
        This property returns the latest timestamp from:
        - Latest deploy (code updates)
        - Latest job execution
        - Latest cronjob configuration
        
        This gives users insight into when the spider was last active, whether through
        code updates (deploys) or data collection (jobs).
        """

        # Use a single query with subqueries for better performance
        latest_dates = Spider.objects.filter(sid=self.sid).aggregate(
            latest_deploy=models.Max('deploy__created'),
            latest_job=models.Max('jobs__created'),
            latest_cronjob=models.Max('cronjobs__created')
        )
        
        # Filter out None values and get the most recent date
        valid_dates = [d for d in latest_dates.values() if d is not None]
        return max(valid_dates) if valid_dates else None


class Deploy(models.Model):
    SUCCESS_STATUS = "SUCCESS"
    BUILDING_STATUS = "BUILDING"
    DOWNLOADING_STATUS = "DOWNLOADING"
    FAILURE_STATUS = "FAILURE"
    CANCELED_STATUS = "CANCELED"
    STATUS_OPTIONS = [
        (SUCCESS_STATUS, "Success"),
        (BUILDING_STATUS, "Building"),
        (DOWNLOADING_STATUS, "Downloading"),
        (FAILURE_STATUS, "Failure"),
        (CANCELED_STATUS, "Canceled"),
    ]
    did = models.AutoField(
        primary_key=True, help_text="A unique integer value identifying this deploy."
    )
    created = models.DateTimeField(
        auto_now_add=True, editable=False, help_text="Deploy creation date."
    )
    spiders = models.ManyToManyField(Spider, help_text="Spiders in this deploy.")
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, help_text="User who performed the deploy."
    )
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, help_text="Project UUID."
    )
    status = models.CharField(
        max_length=12,
        choices=STATUS_OPTIONS,
        default=BUILDING_STATUS,
        help_text="Deploy status.",
    )
    resource = models.ForeignKey(
        "Resource",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="deploys",
        help_text="Optional control-plane resource for this deploy.",
    )

    class Meta:
        ordering = ["-created"]


class SpiderCronJob(models.Model):
    ACTIVE_STATUS = "ACTIVE"
    DISABLED_STATUS = "DISABLED"
    STATUS_OPTIONS = [
        (ACTIVE_STATUS, "Active"),
        (DISABLED_STATUS, "Disabled"),
    ]

    cjid = models.AutoField(
        primary_key=True, help_text="A unique integer value identifying this cron job."
    )
    spider = models.ForeignKey(
        Spider,
        on_delete=models.CASCADE,
        related_name="cronjobs",
        help_text="Spider sid.",
    )
    schedule = models.CharField(
        max_length=20, blank=True, help_text="Cron job schedule definition."
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_OPTIONS,
        default=ACTIVE_STATUS,
        help_text="Cron job status.",
    )
    created = models.DateTimeField(
        auto_now_add=True, editable=False, help_text="Cron job creation date."
    )
    unique_collection = models.BooleanField(
        default=False,
        help_text="True if this cron job stores its items in a unique collection.",
    )
    data_status = models.CharField(
        max_length=20,
        choices=DataStatus.HIGH_LEVEL_OPTIONS,
        default=DataStatus.PERSISTENT_STATUS,
        help_text="Data status.",
    )
    data_expiry_days = models.PositiveSmallIntegerField(
        null=True, help_text="Days before data is deleted."
    )
    deleted = models.BooleanField(
        default=False, help_text="Whether the Cronjob has been deleted."
    )
    resource_tier = models.CharField(
        max_length=50,
        choices=TIER_CHOICES,
        default=DEFAULT_TIER,
        help_text="Resource tier for jobs created by this cron job.",
    )

    class Meta:
        ordering = ["-created"]

    @property
    def name(self):
        return "scj-{}-{}-{}".format(
            self.cjid, self.spider.sid, self.spider.project.pid
        )

    @property
    def key(self):
        return "{}.{}.{}".format(self.cjid, self.spider.sid, self.spider.project.pid)


class SpiderJob(models.Model):
    WAITING_STATUS = "WAITING"
    RUNNING_STATUS = "RUNNING"
    STOPPED_STATUS = "STOPPED"
    COMPLETED_STATUS = "COMPLETED"
    IN_QUEUE_STATUS = "IN_QUEUE"
    ERROR_STATUS = "ERROR"
    STATUS_OPTIONS = [
        (IN_QUEUE_STATUS, "In queue"),
        (WAITING_STATUS, "Waiting"),
        (RUNNING_STATUS, "Running"),
        (STOPPED_STATUS, "Stopped"),
        (COMPLETED_STATUS, "Completed"),
        (ERROR_STATUS, "Error"),
    ]

    jid = models.AutoField(
        primary_key=True, help_text="A unique integer value identifying this job."
    )
    spider = models.ForeignKey(
        Spider, on_delete=models.CASCADE, related_name="jobs", help_text="Spider sid."
    )
    cronjob = models.ForeignKey(
        SpiderCronJob,
        on_delete=models.CASCADE,
        related_name="jobs",
        null=True,
        help_text="Related cron job.",
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_OPTIONS,
        default=WAITING_STATUS,
        help_text="Job status.",
    )
    data_status = models.CharField(
        max_length=20,
        choices=DataStatus.JOB_LEVEL_OPTIONS,
        default=DataStatus.PERSISTENT_STATUS,
        help_text="Data status.",
    )
    data_expiry_days = models.PositiveSmallIntegerField(
        null=True, help_text="Days before data is deleted."
    )
    created = models.DateTimeField(
        auto_now_add=True, editable=False, help_text="Job creation date."
    )
    lifespan = models.DurationField(
        default=timedelta(0),
        help_text="The elapsed seconds the spider job was running.",
    )
    total_response_bytes = models.PositiveBigIntegerField(
        default=0, help_text="The total bytes received in responses."
    )
    item_count = models.PositiveBigIntegerField(
        default=0, help_text="The number of items extracted in the job."
    )
    request_count = models.PositiveBigIntegerField(
        default=0, help_text="The number of requests made by the spider job."
    )
    database_insertion_progress = models.FloatField(
        default=0, help_text="Percentage of items inserted into the database."
    )
    exclude_from_insertion_updates = models.BooleanField(
        default=False, help_text="Whether the job should be excluded from further progress updates."
    )
    # proxy_usage_data follows this format:
    # {
    #   "proxy_name": <proxy_name>,
    #   "bytes": <bytes>,
    # }
    proxy_usage_data = models.JSONField(
        default=dict,
        help_text="Proxy Usage data.",
    )
    resource_tier = models.CharField(
        max_length=50,
        choices=TIER_CHOICES,
        default=DEFAULT_TIER,
        help_text="Resource tier for K8s pod allocation.",
    )
    resource = models.ForeignKey(
        "Resource",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="spider_jobs",
        help_text="Optional control-plane resource for this job.",
    )

    class Meta:
        ordering = ["-created"]

    @property
    def name(self):
        return "sj-{}-{}".format(self.jid, self.spider.project.pid)

    @property
    def key(self):
        return "{}.{}.{}".format(self.jid, self.spider.sid, self.spider.project.pid)

    @property
    def job_status(self):
        return self.status


class SpiderJobArg(models.Model):
    aid = models.AutoField(
        primary_key=True,
        help_text="A unique integer value identifying this job argument.",
    )
    job = models.ForeignKey(
        SpiderJob,
        on_delete=models.CASCADE,
        related_name="args",
        null=True,
        help_text="Job jid.",
    )
    cronjob = models.ForeignKey(
        SpiderCronJob,
        on_delete=models.CASCADE,
        related_name="cargs",
        null=True,
        help_text="Cron job cjid.",
    )
    name = models.CharField(max_length=1000, help_text="Argument name.")
    value = models.CharField(max_length=1000, help_text="Argument value.")


class SpiderJobEnvVar(models.Model):
    evid = models.AutoField(
        primary_key=True,
        help_text="A unique integer value identifying this job env variable.",
    )

    def __str__(self):
        return f"EnvVar ID: {self.evid}, Name: {self.name}, Value: {self.value}, Masked: {self.masked}"

    job = models.ForeignKey(
        SpiderJob,
        on_delete=models.CASCADE,
        related_name="env_vars",
        null=True,
        help_text="Job jid.",
    )
    cronjob = models.ForeignKey(
        SpiderCronJob,
        on_delete=models.CASCADE,
        related_name="cenv_vars",
        null=True,
        help_text="Cron job cjid.",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="env_vars",
        null=True,
        help_text="Project pid.",
    )
    spider = models.ForeignKey(
        Spider,
        on_delete=models.CASCADE,
        related_name="env_vars",
        null=True,
        help_text="Spider sid.",
    )
    name = models.CharField(max_length=1000, help_text="Env variable name.")
    value = models.CharField(max_length=12000, help_text="Env variable value.")
    masked = models.BooleanField(
        default=False, help_text="Whether the env variable value is masked."
    )


class SpiderJobTag(models.Model):
    tid = models.AutoField(
        primary_key=True, help_text="A unique integer value identifying this tag."
    )
    name = models.CharField(max_length=50, help_text="Tag name.")
    jobs = models.ManyToManyField(
        SpiderJob,
        related_name="tags",
        blank=True,
        help_text="Related jobs to this tag.",
    )
    cronjobs = models.ManyToManyField(
        SpiderCronJob,
        related_name="ctags",
        blank=True,
        help_text="Related cron jobs to this tag.",
    )


class Resource(models.Model):
    KIND_OPTIONS = [
        (ResourceKind.SPIDER_JOB, "Spider Job"),
        (ResourceKind.PROJECT_DEPLOY, "Project Deploy"),
    ]
    PHASE_OPTIONS = [
        (ResourcePhase.PENDING, "Pending"),
        (ResourcePhase.PROVISIONING, "Provisioning"),
        (ResourcePhase.RUNNING, "Running"),
        (ResourcePhase.STOPPING, "Stopping"),
        (ResourcePhase.TERMINATED, "Terminated"),
        (ResourcePhase.FAILED, "Failed"),
    ]

    rid = models.AutoField(
        primary_key=True, help_text="A unique integer value identifying this resource."
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="resources",
        help_text="Project UUID.",
    )
    kind = models.CharField(
        max_length=32,
        choices=KIND_OPTIONS,
        help_text="Resource kind.",
    )
    phase = models.CharField(
        max_length=32,
        choices=PHASE_OPTIONS,
        default=ResourcePhase.PENDING,
        help_text="Resource lifecycle phase.",
    )
    desired_spec = models.JSONField(
        default=dict,
        help_text="Desired resource spec managed by the control plane.",
    )
    observed_state = models.JSONField(
        default=dict,
        help_text="Last observed state reported by workers/backends.",
    )
    external_ref = models.JSONField(
        default=dict,
        help_text="References to provider/runtime objects (e.g. job names or IDs).",
    )
    error_message = models.TextField(
        blank=True,
        default="",
        help_text="Latest reconciliation error message.",
    )
    retry_count = models.PositiveIntegerField(
        default=0,
        help_text="Number of reconciliation retries for this resource.",
    )
    created = models.DateTimeField(
        auto_now_add=True, editable=False, help_text="Resource creation date."
    )
    updated = models.DateTimeField(auto_now=True, help_text="Resource update date.")

    class Meta:
        ordering = ["-created"]


class UsageRecord(models.Model):
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        help_text="Project to which the usage record corresponds.",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, editable=False, help_text="Usage record creation date."
    )
    processing_time = models.DurationField(help_text="Time of CPU use.")
    network_usage = models.PositiveBigIntegerField(
        help_text="Amount of network bytes used."
    )
    item_count = models.PositiveBigIntegerField(help_text="Amount of items extracted.")
    request_count = models.PositiveBigIntegerField(help_text="Amount of requests made.")
    items_data_size = models.PositiveBigIntegerField(
        help_text="Amount in bytes occupied by items in the database"
    )
    residential_proxy_usage = models.PositiveBigIntegerField(
        default=0,
        help_text="Amount in bytes occupied by residential proxy responses in the database",
    )
    datacenter_proxy_usage = models.PositiveBigIntegerField(
        default=0,
        help_text="Amount in bytes occupied by datacenter proxy responses in the database",
    )

    requests_data_size = models.PositiveBigIntegerField(
        help_text="Amount in bytes occupied by requests in the database"
    )
    logs_data_size = models.PositiveBigIntegerField(
        help_text="Amount in bytes occupied by logs in the database"
    )

    class Meta:
        ordering = ["-created_at"]


class MeteredUsageRecord(models.Model):
    """Append-only metered usage fact. Do not update or delete rows except retention jobs.

    **Flow** rows (``DELTA_SLICE``, ``JOB_CLOSE``, ``ADJUSTMENT``, ``DATA_DELETE``)
    record per-event consumption in the ``metrics`` JSON payload (network_bytes,
    request_count, item_count, storage_bytes, runtime_seconds, proxy_bytes, …).
    Storage bytes come from combined Redis object-byte stats, diffed between
    samples and reconciled at job close when hourly metering is on.
    """

    class Kind(models.TextChoices):
        JOB_CLOSE = "JOB_CLOSE", "Job close"
        DATA_DELETE = "DATA_DELETE", "Data delete"
        ADJUSTMENT = "ADJUSTMENT", "Adjustment"
        DELTA_SLICE = "DELTA_SLICE", "Delta slice"

    class AdjustmentReason(models.TextChoices):
        RECONCILE_SCRAPY_FINAL = (
            "RECONCILE_SCRAPY_FINAL",
            "Reconcile hourly slices vs final Scrapy totals",
        )
        RECONCILE_STORAGE = "RECONCILE_STORAGE", "Reconcile storage totals"
        MANUAL = "MANUAL", "Manual adjustment"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recorded_at = models.DateTimeField(
        auto_now_add=True,
        editable=False,
        help_text="Server time when this row was inserted.",
    )
    idempotency_key = models.CharField(
        max_length=512,
        unique=True,
        null=True,
        blank=True,
        help_text="Unique when set so Celery retries do not double-insert.",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="metered_usage_records",
        help_text="Project this usage roll ups to.",
    )
    interval_start = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            "Half-open interval ``[interval_start, interval_end)``. For ``DELTA_SLICE``, "
            "the Redis sample window. For ``JOB_CLOSE``, ``ADJUSTMENT``, and ``DATA_DELETE``, "
            "a minimal slice ``[t, t + 1 microsecond)`` anchoring event time ``t`` for bucketing."
        ),
    )
    interval_end = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Exclusive end of the half-open interval (see ``interval_start``).",
    )
    kind = models.CharField(
        max_length=32,
        choices=Kind.choices,
        help_text="Fact classification.",
    )
    source_ref = models.CharField(
        max_length=512,
        blank=True,
        default="",
        help_text="Optional cross-system reference (e.g. spider run id).",
    )
    adjustment_reason = models.CharField(
        max_length=64,
        blank=True,
        default="",
        choices=AdjustmentReason.choices,
        help_text="Set for ADJUSTMENT rows.",
    )
    resource_kind = models.CharField(
        max_length=64,
        help_text=(
            "Generic resource type for control-plane attribution "
            "(e.g. SpiderJob, BuildJob, RawSink)."
        ),
    )
    resource_id = models.CharField(
        max_length=512,
        help_text="Opaque resource identifier within resource_kind.",
    )
    reporter = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="Service that emitted this row (e.g. estela, bitmaker-proxy).",
    )
    metrics = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Open metric payload keyed by canonical names (network_bytes, storage_bytes, "
            "build_duration_seconds, …). Primary source of truth for usage facts."
        ),
    )

    class Meta:
        ordering = ["-recorded_at"]
        indexes = [
            models.Index(fields=["project", "interval_start"]),
            models.Index(fields=["project", "recorded_at"]),
            models.Index(
                fields=["project", "resource_kind", "resource_id", "interval_start"]
            ),
        ]

    def __str__(self):
        return f"{self.kind} project={self.project_id} at {self.recorded_at}"


class Activity(models.Model):
    aid = models.AutoField(
        primary_key=True, help_text="A unique integer value identifying this activity."
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="activities",
        help_text="User who performed the activity.",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="activities",
        help_text="Project where the activity was performed.",
    )
    created = models.DateTimeField(
        auto_now_add=True,
        help_text="Date when the activity was performed.",
    )
    description = models.CharField(max_length=1000, help_text="Activity description.")

    class Meta:
        ordering = ["-created"]


class Notification(models.Model):
    nid = models.AutoField(
        primary_key=True,
        help_text="A unique integer value identifying each notification",
    )
    activity = models.ForeignKey(
        Activity,
        on_delete=models.CASCADE,
        related_name="notifications",
        help_text="Activity that originated the notification.",
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        help_text="User that received the notification.",
    )
    seen = models.BooleanField(
        default=False, help_text="Whether the notification was seen."
    )


class ProxyProvider(models.Model):
    proxyid = models.AutoField(
        primary_key=True, help_text="A unique integer value identifying this proxy."
    )
    username = models.CharField(max_length=255, help_text="The username for the proxy")
    password = models.CharField(max_length=255, help_text="The password for the proxy")
    host = models.CharField(max_length=255, help_text="The host for the proxy")
    port = models.CharField(max_length=5, help_text="The port for the proxy")
    name = models.CharField(max_length=255, help_text="A name to identify the proxy")

    description = models.CharField(
        max_length=1000, help_text="A description for the proxy"
    )

    # You can add a brief help text for the entire model here.
    help_text = "A model to store proxy information for your application."

    # Define the on_delete behavior for ForeignKey relationships.
    # Since there are no ForeignKey fields in this model, we'll omit this.

    # on_delete=models.CASCADE (example)

    def __str__(self):
        return self.name




class RunToken(models.Model):
    """What a job's or a deploy's container reports back with. One per run: it reaches only
    that run's own endpoint, and stops working as soon as the run is over. Only the hash is
    stored.

    It replaces handing the container a person's DRF token, which never expires and can do
    anything that person can.
    """

    # A hyphen, not the API keys' underscore, so nothing that tells API keys apart by their
    # `estela_` prefix (ApiKeyAuthentication, a proxy rule) can mistake one for the other.
    KEY_PREFIX = "estela-run_"

    key_hash = models.CharField(max_length=64, unique=True, help_text="SHA-256 of the token.")
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, help_text="Who the run acts as."
    )
    job = models.ForeignKey(
        SpiderJob, null=True, blank=True, on_delete=models.CASCADE, related_name="run_tokens"
    )
    deploy = models.ForeignKey(
        Deploy, null=True, blank=True, on_delete=models.CASCADE, related_name="run_tokens"
    )
    created = models.DateTimeField(auto_now_add=True)

    @property
    def run_is_over(self):
        if self.job_id:
            return self.job.status in (
                SpiderJob.COMPLETED_STATUS,
                SpiderJob.ERROR_STATUS,
                SpiderJob.STOPPED_STATUS,
            )
        return self.deploy.status in (
            Deploy.SUCCESS_STATUS,
            Deploy.FAILURE_STATUS,
            Deploy.CANCELED_STATUS,
        )
