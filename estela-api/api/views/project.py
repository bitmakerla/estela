from datetime import datetime, timedelta

from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import OuterRef, Q, Subquery
from django.shortcuts import get_object_or_404
from drf_yasg import openapi
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ParseError, PermissionDenied
from rest_framework.response import Response

from api import errors
from api.mixins import ActionHandlerMixin, BaseViewSet
from api.operators import is_operator
from api.ownership import (
    check_role_may_be_granted,
    first_owner_for,
    onboarded_orgs,
    own_org,
    owner_for_new_project,
    owners_required,
)
from api.serializers.cronjob import ProjectCronJobSerializer, SpiderCronJobSerializer
from api.serializers.job import ProjectJobSerializer, SpiderJobSerializer
from api.serializers.project import (
    ActivitySerializer,
    OwnerOrgsSerializer,
    ProjectActivitySerializer,
    ProjectSerializer,
    ProjectUpdateSerializer,
    ProjectUsageSerializer,
    UsageRecordSerializer,
)
from api.utils import update_env_vars, update_stats_from_redis
from core.models import (
    Activity,
    ApiKey,
    DataStatus,
    Permission,
    Project,
    Spider,
    SpiderCronJob,
    SpiderJob,
    UsageRecord,
    User,
)
from core.tiers import get_tier_resources
from core.utils import parse_memory_to_mi


class ProjectViewSet(BaseViewSet, ActionHandlerMixin, viewsets.ModelViewSet):
    api_key_write_scope = ApiKey.MANAGE_SCOPE

    model_class = Project
    queryset = Project.objects.all()
    serializer_class = ProjectSerializer
    lookup_field = "pid"

    MAX_PAGINATION_SIZE = 100
    MIN_PAGINATION_SIZE = 1
    DEFAULT_PAGINATION_SIZE = 10

    def get_parameters(self, request):
        page = int(request.query_params.get("page", 1))
        page_size = int(
            request.query_params.get("page_size", self.DEFAULT_PAGINATION_SIZE)
        )
        return page, page_size

    ALLOWED_ORDERING_FIELDS = {
        "name", "-name",
        "category", "-category",
        "framework", "-framework",
        "created", "-created",
        "last_modified", "-last_modified",
        "role", "-role",
    }

    def get_queryset(self):

        queryset = (
            Project.objects.filter(deleted=False)
            if is_operator(self.request.user)
            else self.request.user.project_set.filter(deleted=False)
        )
        search = self.request.query_params.get("search", "")
        if search:
            queryset = queryset.filter(name__icontains=search)
        ordering = self.request.query_params.get("ordering", "")
        if ordering in self.ALLOWED_ORDERING_FIELDS:
            field = ordering.lstrip("-")
            prefix = "-" if ordering.startswith("-") else ""
            if field == "created":
                queryset = queryset.order_by(f"{prefix}created")
            elif field == "last_modified":
                queryset = queryset.order_by(f"{prefix}last_modified")
            elif field == "role":
                role_subquery = Subquery(
                    Permission.objects.filter(
                        project=OuterRef("pk"),
                        user=self.request.user,
                    ).values("permission")[:1]
                )
                queryset = queryset.annotate(
                    user_role=role_subquery
                ).order_by(f"{prefix}user_role")
            else:
                queryset = queryset.order_by(ordering)
        return queryset

    @swagger_auto_schema(
        manual_parameters=[
            openapi.Parameter("page", openapi.IN_QUERY, type=openapi.TYPE_INTEGER, required=False),
            openapi.Parameter("page_size", openapi.IN_QUERY, type=openapi.TYPE_INTEGER, required=False),
            openapi.Parameter("search", openapi.IN_QUERY, type=openapi.TYPE_STRING, required=False),
            openapi.Parameter("ordering", openapi.IN_QUERY, type=openapi.TYPE_STRING, required=False,
                              description="Order by: name, category, framework, created, last_modified, role (prefix with - for desc)"),
        ],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    def perform_create(self, serializer):
        requested_org_id = serializer.validated_data.pop("owner_org_id", None)
        owner_email = serializer.validated_data.pop("owner_email", None)
        owner, first_owner, pending_owner = {}, None, None
        if owners_required():
            # Before saving: a Project the Registry could not give an owner is not created.
            owner_org_id, billing_account_id = owner_for_new_project(
                self.request.user, requested_org_id
            )
            # An Operator's Project for another Org is owned by a User of that Org (ADR 0018), or
            # will be from their first sign-in when they have no estela account yet, or is managed
            # by Bitmaker when the Operator names nobody (ADR 0019).
            if owner_org_id != own_org(self.request.user):
                first_owner, pending_owner = first_owner_for(owner_org_id, owner_email)
            owner = {"owner_org_id": owner_org_id, "billing_account_id": billing_account_id}
            if pending_owner:
                owner["pending_owner_email"] = pending_owner
        instance = serializer.save(**owner)
        if first_owner:
            instance.users.add(
                first_owner, through_defaults={"permission": Permission.OWNER_PERMISSION}
            )
            instance.users.add(
                self.request.user,
                through_defaults={"permission": Permission.ADMIN_PERMISSION},
            )
        else:
            instance.users.add(
                self.request.user,
                through_defaults={"permission": Permission.OWNER_PERMISSION},
            )
        UsageRecord.objects.create(
            project=instance,
            processing_time=timedelta(0),
            network_usage=0,
            item_count=0,
            request_count=0,
            items_data_size=0,
            requests_data_size=0,
            logs_data_size=0,
        )
        if first_owner:
            for_org = f" for Org {instance.owner_org_id}, owned by {first_owner.email}"
        elif pending_owner:
            for_org = (
                f" for Org {instance.owner_org_id}, owned by {pending_owner} from their first sign-in"
            )
        elif instance.owner_org_id and instance.owner_org_id != own_org(self.request.user):
            # A managed Project (ADR 0019): the customer never signs in, Bitmaker runs it.
            for_org = f" for Org {instance.owner_org_id}, managed by Bitmaker (no owner in that Org)"
        else:
            for_org = ""
        self.save_action(
            user=self.request.user,
            description=f"created project {instance.name} ({instance.pid}){for_org}.",
            project=instance,
        )

    @swagger_auto_schema(
        responses={status.HTTP_200_OK: OwnerOrgsSerializer()},
        paginator_inspectors=[],
    )
    @action(detail=False, methods=["GET"], pagination_class=None)
    def owner_orgs(self, request, *args, **kwargs):
        """The onboarded Orgs an Operator may pick as a new Project's owner (ADR 0018)."""
        if not is_operator(request.user):
            raise PermissionDenied({"detail": "Only Operators create Projects for other Orgs."})
        if not owners_required():
            return Response({"results": []})
        orgs = sorted(onboarded_orgs(), key=lambda a: (a.get("name") or "").lower())
        return Response(
            {
                "results": [
                    {
                        "owner_org_id": a["zitadel_org_id"],
                        "name": a.get("name") or "",
                        "billing_state": a["billing_state"],
                    }
                    for a in orgs
                ]
            }
        )

    @swagger_auto_schema(
        request_body=ProjectUpdateSerializer,
        responses={status.HTTP_200_OK: ProjectUpdateSerializer()},
    )
    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        serializer = ProjectUpdateSerializer(
            instance, data=request.data, partial=partial
        )
        serializer.is_valid(raise_exception=True)

        name = serializer.validated_data.get("name", "")
        user_email = serializer.validated_data.pop("email", "")
        action = serializer.validated_data.pop("action", "")
        permission = serializer.validated_data.pop("permission", "")
        data_status = serializer.validated_data.pop("data_status", "")
        data_expiry_days = serializer.validated_data.pop("data_expiry_days", 0)
        description = ""
        framework = serializer.validated_data.pop("framework", "")
        env_vars = serializer.validated_data.pop("env_vars", None)

        if name:
            old_name = instance.name
            instance.name = name
            description = f"renamed project {old_name} ({instance.pid}) to {name}."

        if framework and framework != instance.framework:
            instance.framework = framework
            description = f"changed the framework to {framework}."

        if env_vars is not None:
            update_env_vars(instance, env_vars, level="project")

        user = request.user
        operator = is_operator(user)
        if user_email and (operator or user_email != user.email):
            if not operator and not (
                user.permission_set.get(project=instance).permission
                in [Permission.ADMIN_PERMISSION, Permission.OWNER_PERMISSION]
            ):
                raise PermissionDenied(
                    {"permission": "You do not have permission to do this."}
                )

            affected_user = User.objects.filter(email=user_email)
            if not affected_user:
                raise NotFound({"email": "User does not exist."})

            affected_user = affected_user.get()
            if action in ("add", "update"):
                check_role_may_be_granted(instance, affected_user)
            existing_permission = affected_user.permission_set.filter(
                project=instance
            ).first()
            if (
                existing_permission
                and existing_permission.permission == Permission.OWNER_PERMISSION
            ):
                raise ParseError(
                    {"error": "You cannot modify the permissions of an owner user."}
                )

            if action == "add":
                instance.users.add(
                    affected_user, through_defaults={"permission": permission}
                )
                description = f"added user {user_email} with role {permission}."
            elif action == "remove":
                instance.users.remove(affected_user)
                description = f"removed user {user_email}."
            elif action == "update":
                if permission == Permission.OWNER_PERMISSION:
                    if not operator:
                        raise PermissionDenied(
                            {"permission": "You do not have permission to do this."}
                        )
                    old_owner = instance.users.filter(
                        permission__permission=Permission.OWNER_PERMISSION
                    ).get()
                    instance.users.remove(old_owner)
                    instance.users.add(
                        old_owner,
                        through_defaults={"permission": Permission.ADMIN_PERMISSION},
                    )
                instance.users.remove(affected_user)
                instance.users.add(
                    affected_user, through_defaults={"permission": permission}
                )
                description = f"updated {user_email}'s permissions to {permission}."
            else:
                raise ParseError({"error": "Action not supported."})

        if data_status:
            if data_status == DataStatus.PERSISTENT_STATUS:
                instance.data_status = DataStatus.PERSISTENT_STATUS
                description = "changed data persistence to persistent."
                
                # Apply to existing spiders if requested
                if serializer.validated_data.get('apply_to_existing_spiders', False):
                    Spider.objects.filter(project=instance).update(
                        data_status=DataStatus.PERSISTENT_STATUS
                    )
                    description += " Applied to all existing spiders."
                    
            elif data_status == DataStatus.PENDING_STATUS and data_expiry_days > 0:
                instance.data_status = DataStatus.PENDING_STATUS
                instance.data_expiry_days = data_expiry_days
                description = f"changed data persistence to {data_expiry_days} days."
                
                # Apply to existing spiders if requested
                if serializer.validated_data.get('apply_to_existing_spiders', False):
                    Spider.objects.filter(project=instance).update(
                        data_status=DataStatus.PENDING_STATUS,
                        data_expiry_days=data_expiry_days
                    )
                    description += " Applied to all existing spiders."
            else:
                raise ParseError({"error": errors.INVALID_DATA_STATUS})

        self.save_action(
            user=self.request.user,
            description=description,
            project=instance,
        )

        serializer.save()
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_200_OK, headers=headers)

    @swagger_auto_schema(
        responses={status.HTTP_204_NO_CONTENT: "Project deleted"},
    )
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        project = get_object_or_404(Project, pid=self.kwargs["pid"])
        self.save_action(
            user=self.request.user,
            description=f"deleted project {instance.name} ({instance.pid}).",
            project=project,
        )
        self.perform_destroy(instance)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def perform_destroy(self, instance):
        instance.deleted = True
        instance.save()

    @swagger_auto_schema(
        methods=["GET"],
        manual_parameters=[
            openapi.Parameter(
                "page",
                openapi.IN_QUERY,
                description="A page number within the paginated result set.",
                type=openapi.TYPE_NUMBER,
                required=False,
            ),
            openapi.Parameter(
                "page_size",
                openapi.IN_QUERY,
                description="Number of results to return per page.",
                type=openapi.TYPE_NUMBER,
                required=False,
            ),
        ],
        responses={status.HTTP_200_OK: ProjectJobSerializer()},
    )
    @action(methods=["GET"], detail=True)
    def jobs(self, request, *args, **kwargs):
        page, page_size = self.get_parameters(request)

        if page_size > self.MAX_PAGINATION_SIZE or page_size < self.MIN_PAGINATION_SIZE:
            raise ParseError({"error": errors.INVALID_PAGE_SIZE})
        if page < 1:
            raise ParseError({"error": errors.INVALID_PAGE_SIZE})
        spider_set = Spider.objects.filter(project=kwargs["pid"])
        sid_set = spider_set.values_list("pk", flat=True)
        jobs_set = SpiderJob.objects.filter(spider__in=sid_set)
        for job in jobs_set:
            if job.status == SpiderJob.RUNNING_STATUS:
                update_stats_from_redis(job)
        paginator_result = Paginator(jobs_set, page_size)
        page_result = paginator_result.page(page)
        results = SpiderJobSerializer(page_result, many=True)
        return Response(
            {"results": results.data, "count": jobs_set.count()},
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def _filter_cronjobs(cronjobs, params):
        cron_status = params.get("status")
        if cron_status:
            if cron_status not in (
                SpiderCronJob.ACTIVE_STATUS,
                SpiderCronJob.DISABLED_STATUS,
            ):
                raise ParseError({"status": "Use ACTIVE or DISABLED."})
            cronjobs = cronjobs.filter(status=cron_status)
        spider = params.get("spider")
        if spider:
            if not spider.isdigit():
                raise ParseError({"spider": "Use the spider's numeric ID."})
            cronjobs = cronjobs.filter(spider__sid=int(spider))
        search = (params.get("search") or "").strip()
        if search:
            match = (
                Q(spider__name__icontains=search)
                | Q(cargs__name__icontains=search)
                | Q(cargs__value__icontains=search)
                | Q(ctags__name__icontains=search)
            )
            cjid = search.lower().removeprefix("sche-job-")
            if cjid.isdigit():
                match |= Q(cjid=int(cjid))
            matching = cronjobs.filter(match).values("cjid")
            cronjobs = cronjobs.filter(cjid__in=matching)
        return cronjobs

    @swagger_auto_schema(
        methods=["GET"],
        manual_parameters=[
            openapi.Parameter(
                "page",
                openapi.IN_QUERY,
                description="A page number within the paginated result set.",
                type=openapi.TYPE_NUMBER,
                required=False,
            ),
            openapi.Parameter(
                "page_size",
                openapi.IN_QUERY,
                description="Number of results to return per page.",
                type=openapi.TYPE_NUMBER,
                required=False,
            ),
            openapi.Parameter(
                "search",
                openapi.IN_QUERY,
                description=(
                    "Cron jobs whose spider name, argument name or value, or tag contains "
                    "this text (case ignored), or whose ID it is."
                ),
                type=openapi.TYPE_STRING,
                required=False,
            ),
            openapi.Parameter(
                "status",
                openapi.IN_QUERY,
                description="Only cron jobs in this status.",
                type=openapi.TYPE_STRING,
                enum=[SpiderCronJob.ACTIVE_STATUS, SpiderCronJob.DISABLED_STATUS],
                required=False,
            ),
            openapi.Parameter(
                "spider",
                openapi.IN_QUERY,
                description="Only cron jobs of this spider (sid).",
                type=openapi.TYPE_NUMBER,
                required=False,
            ),
        ],
        responses={status.HTTP_200_OK: ProjectCronJobSerializer()},
    )
    @action(methods=["GET"], detail=True)
    def cronjobs(self, request, *args, **kwargs):
        page, page_size = self.get_parameters(request)
        if page_size > self.MAX_PAGINATION_SIZE or page_size < self.MIN_PAGINATION_SIZE:
            raise ParseError({"error": errors.INVALID_PAGE_SIZE})
        if page < 1:
            raise ParseError({"error": errors.INVALID_PAGE_SIZE})
        spider_set = Spider.objects.filter(project=kwargs["pid"])
        sid_set = spider_set.values_list("pk", flat=True)
        cronjobs_set = SpiderCronJob.objects.filter(spider__in=sid_set, deleted=False)
        cronjobs_set = self._filter_cronjobs(cronjobs_set, request.query_params)
        paginator_result = Paginator(cronjobs_set, page_size)
        page_result = paginator_result.page(page)
        results = SpiderCronJobSerializer(page_result, many=True)
        return Response(
            {"results": results.data, "count": cronjobs_set.count()},
            status=status.HTTP_200_OK,
        )

    @swagger_auto_schema(
        methods=["GET"],
        responses={status.HTTP_200_OK: ProjectUsageSerializer()},
    )
    @action(methods=["GET"], detail=True)
    def current_usage(self, request, *args, **kwargs):
        project = Project.objects.get(pid=kwargs["pid"])
        serializer = ProjectUsageSerializer(
            UsageRecord.objects.filter(project=project).first()
        )
        return Response(
            serializer.data,
            status=status.HTTP_200_OK,
        )

    @swagger_auto_schema(
        methods=["GET"],
        manual_parameters=[
            openapi.Parameter(
                "start_date",
                openapi.IN_QUERY,
                description="Start of date range.",
                type=openapi.TYPE_STRING,
                required=False,
            ),
            openapi.Parameter(
                "end_date",
                openapi.IN_QUERY,
                description="End of date range.",
                type=openapi.TYPE_STRING,
                required=False,
            ),
        ],
        responses={status.HTTP_200_OK: UsageRecordSerializer(many=True)},
    )
    @action(methods=["GET"], detail=True)
    def usage(self, request, *args, **kwargs):
        project = Project.objects.get(pid=kwargs["pid"])
        start_date = request.query_params.get(
            "start_date", datetime.today().replace(day=1)
        )
        end_date = request.query_params.get("end_date", datetime.utcnow())
        serializer = UsageRecordSerializer(
            UsageRecord.objects.filter(
                project=project, created_at__range=[start_date, end_date]
            ),
            many=True,
        )
        return Response(
            serializer.data,
            status=status.HTTP_200_OK,
        )

    @swagger_auto_schema(
        methods=["GET"],
        manual_parameters=[
            openapi.Parameter(
                "page",
                openapi.IN_QUERY,
                description="A page number within the paginated result set.",
                type=openapi.TYPE_NUMBER,
                required=False,
            ),
            openapi.Parameter(
                "page_size",
                openapi.IN_QUERY,
                description="Number of results to return per page.",
                type=openapi.TYPE_NUMBER,
                required=False,
            ),
        ],
        responses={status.HTTP_200_OK: ProjectActivitySerializer()},
    )
    @action(methods=["GET"], detail=True)
    def activities(self, request, *args, **kwargs):
        page, page_size = self.get_parameters(request)
        if page_size > self.MAX_PAGINATION_SIZE or page_size < self.MIN_PAGINATION_SIZE:
            raise ParseError({"error": errors.INVALID_PAGE_SIZE})
        if page < 1:
            raise ParseError({"error": errors.INVALID_PAGE_SIZE})
        project = Project.objects.get(pid=kwargs["pid"])
        activities_set = Activity.objects.filter(project=project)
        paginator_result = Paginator(activities_set, page_size)
        page_result = paginator_result.page(page)
        serializer = ActivitySerializer(page_result, many=True)
        return Response(
            {"results": serializer.data, "count": activities_set.count()},
            status=status.HTTP_200_OK,
        )

    @swagger_auto_schema(
        methods=["GET"],
        responses={
            status.HTTP_200_OK: openapi.Schema(
                type=openapi.TYPE_OBJECT,
                properties={
                    "memory_used": openapi.Schema(type=openapi.TYPE_NUMBER, description="Memory currently in use (Mi)."),
                    "memory_quota": openapi.Schema(type=openapi.TYPE_NUMBER, description="Owner's total memory quota across all their projects (Mi)."),
                    "used_pct": openapi.Schema(type=openapi.TYPE_NUMBER, description="Percentage of quota in use."),
                },
            )
        },
    )
    @action(methods=["GET"], detail=True)
    def resource_status(self, request, *args, **kwargs):
        project = self.get_object()
        owner = project.users.filter(
            permission__permission=Permission.OWNER_PERMISSION
        ).first()
        if owner is None:
            return Response(
                {"memory_used": 0, "memory_quota": 0, "used_pct": 0},
                status=status.HTTP_200_OK,
            )

        owner_projects = Project.objects.filter(
            permission__user=owner,
            permission__permission=Permission.OWNER_PERMISSION,
        )
        active_jobs = SpiderJob.objects.filter(
            spider__project__in=owner_projects,
            status__in=[SpiderJob.WAITING_STATUS, SpiderJob.RUNNING_STATUS],
        )

        memory_used = 0.0
        for job in active_jobs:
            tier = get_tier_resources(job.resource_tier)
            memory_used += parse_memory_to_mi(tier["mem_request"])

        memory_quota = owner.profile.memory_quota
        used_pct = round((memory_used / memory_quota) * 100, 1) if memory_quota > 0 else 0

        return Response(
            {
                "memory_used": memory_used,
                "memory_quota": memory_quota,
                "used_pct": used_pct,
            },
            status=status.HTTP_200_OK,
        )
