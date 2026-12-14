from django.db import transaction
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from drf_yasg import openapi
from drf_yasg.utils import swagger_auto_schema
from rest_framework import mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import ParseError
from rest_framework.response import Response

from api.filters import SpiderCronJobFilter
from api.mixins import BaseViewSet, ActionHandlerMixin
from api.serializers.cronjob import (
    SpiderCronJobCreateSerializer,
    SpiderCronJobSerializer,
    SpiderCronJobUpdateSerializer,
)
from core.cronjob import create_cronjob, disable_cronjob, run_cronjob_once
from core.models import (
    ApiKey,
    DataStatus,
    Project,
    Spider,
    SpiderCronJob,
    SpiderJobArg,
    SpiderJobEnvVar,
)
from core.tiers import DEFAULT_TIER


class SpiderCronJobViewSet(
    BaseViewSet,
    ActionHandlerMixin,
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.ListModelMixin,
):
    api_key_write_scope = ApiKey.RUN_SCOPE

    model_class = SpiderCronJob
    serializer_class = SpiderCronJobSerializer
    lookup_field = "cjid"
    queryset = SpiderCronJob.objects.all()
    filter_backends = [DjangoFilterBackend]
    filterset_class = SpiderCronJobFilter

    def get_queryset(self):
        if self.request is None:
            return SpiderCronJob.objects.none()
        return self.model_class.objects.filter(
            spider__project__pid=self.kwargs["pid"],
            spider__sid=self.kwargs["sid"],
            deleted=False,
        )

    @swagger_auto_schema(
        manual_parameters=[
            openapi.Parameter(
                name="tag",
                in_=openapi.IN_QUERY,
                type=openapi.TYPE_STRING,
                required=False,
                description="Cron job tag.",
            ),
        ],
    )
    def list(self, *args, **kwargs):
        return super(SpiderCronJobViewSet, self).list(*args, **kwargs)

    @swagger_auto_schema(
        request_body=SpiderCronJobCreateSerializer,
        responses={status.HTTP_201_CREATED: SpiderCronJobCreateSerializer()},
    )
    def create(self, request, *args, **kwargs):
        spider = get_object_or_404(Spider, sid=self.kwargs["sid"], deleted=False)
        project = get_object_or_404(Project, pid=self.kwargs["pid"])
        serializer = SpiderCronJobCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Use default tier if not specified
        if not serializer.validated_data.get("resource_tier"):
            serializer.validated_data["resource_tier"] = DEFAULT_TIER

        data_status = request.data.pop("data_status", DataStatus.PERSISTENT_STATUS)

        if data_status == DataStatus.PENDING_STATUS:
            data_expiry_days = request.data.pop("data_expiry_days", 1)
            if data_expiry_days < 1:
                raise ParseError({"error": "Invalid data expiry days value."})
        else:
            data_expiry_days = None

        cronjob = serializer.save(
            spider=spider,
            data_status=data_status,
            data_expiry_days=data_expiry_days,
        )

        create_cronjob(
            cronjob.name,
            cronjob.key,
            request.data.get("cargs", []),
            request.data.get("cenv_vars", []),
            request.data.get("ctags", []),
            cronjob.schedule,
            data_expiry_days=data_expiry_days,
            resource_tier=cronjob.resource_tier,
        )

        self.save_action(
            user=request.user,
            description=f"scheduled a new Sche-Job-{cronjob.cjid} for spider {spider.name}.",
            project=project,
        )

        headers = self.get_success_headers(serializer.data)
        return Response(
            serializer.data, status=status.HTTP_201_CREATED, headers=headers
        )

    @swagger_auto_schema(
        request_body=SpiderCronJobUpdateSerializer,
        responses={status.HTTP_200_OK: SpiderCronJobUpdateSerializer()},
    )
    def update(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()
        instance = {"object": self.get_object(), "user": request.user}
        serializer = SpiderCronJobUpdateSerializer(
            instance, data=request.data, partial=partial
        )
        serializer.is_valid(raise_exception=True)
        self.perform_update(serializer)

        if getattr(instance, "_prefetched_objects_cache", None):
            instance._prefetched_objects_cache = {}

        return Response(serializer.data, status=status.HTTP_200_OK)

    @swagger_auto_schema(
        responses={status.HTTP_204_NO_CONTENT: "Cronjob deleted"},
    )
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        self.perform_destroy(instance)
        self.save_action(
            user=request.user,
            description=f"deleted Sche-Job-{instance.cjid} for spider {instance.spider.name}.",
            project=instance.spider.project,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    def perform_destroy(self, instance):
        instance.status = SpiderCronJob.DISABLED_STATUS
        disable_cronjob(instance.name)
        instance.deleted = True
        instance.save()

    @swagger_auto_schema(
        methods=["GET"], responses={status.HTTP_200_OK: SpiderCronJobSerializer()}
    )
    @action(methods=["GET"], detail=True)
    def run_once(self, request, *args, **kwargs):
        partial = kwargs.pop("partial", False)
        instance = self.get_object()

        if instance.spider.deleted:
            return Response(
                {"error": "Cannot run: spider no longer exists in the project."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        cronjob = SpiderCronJobSerializer(instance, partial=partial)

        run_cronjob_once(cronjob.data)
        return Response(cronjob.data, status=status.HTTP_200_OK)

    @swagger_auto_schema(
        methods=["POST"],
        request_body=SpiderCronJobUpdateSerializer,
        responses={status.HTTP_201_CREATED: SpiderCronJobSerializer()},
    )
    @action(methods=["POST"], detail=True)
    def clone(self, request, *args, **kwargs):
        """A copy of this cron job: arguments, env variables (masked values included),
        tags, schedule, retention and tier. The body takes the same fields as an update,
        applied to the copy; it starts active unless `status` says otherwise. An env
        variable of the source can be kept by its `evid`."""
        source = self.get_object()
        if source.spider.deleted:
            return Response(
                {"error": "Cannot clone: spider no longer exists in the project."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        overrides = SpiderCronJobUpdateSerializer(
            {"object": source, "user": request.user}, data=request.data, partial=True
        )
        overrides.is_valid(raise_exception=True)

        with transaction.atomic():
            clone = SpiderCronJob.objects.create(
                spider=source.spider,
                schedule=source.schedule,
                unique_collection=source.unique_collection,
                data_status=source.data_status,
                data_expiry_days=source.data_expiry_days,
                resource_tier=source.resource_tier,
            )
            for arg in source.cargs.all():
                SpiderJobArg.objects.create(
                    cronjob=clone, name=arg.name, value=arg.value
                )
            evids = {}
            for env_var in source.cenv_vars.all():
                copy = SpiderJobEnvVar.objects.create(
                    cronjob=clone,
                    name=env_var.name,
                    value=env_var.value,
                    masked=env_var.masked,
                )
                evids[env_var.evid] = copy.evid
            clone.ctags.set(source.ctags.all())
            create_cronjob(
                clone.name,
                clone.key,
                [{"name": a.name, "value": a.value} for a in clone.cargs.all()],
                [],
                [{"name": t.name} for t in clone.ctags.all()],
                clone.schedule,
                data_expiry_days=None
                if clone.data_status == DataStatus.PERSISTENT_STATUS
                else clone.data_expiry_days,
                resource_tier=clone.resource_tier,
            )

            data = dict(request.data)
            if data.get("cenv_vars"):
                # The source's variables, by evid, mean their copies in the clone.
                data["cenv_vars"] = [
                    {
                        **env_var,
                        "evid": evids.get(env_var.get("evid"), env_var.get("evid")),
                    }
                    for env_var in data["cenv_vars"]
                ]
            changes = SpiderCronJobUpdateSerializer(
                {"object": clone, "user": request.user},
                data=data,
                partial=True,
                context={"record_activity": False},
            )
            changes.is_valid(raise_exception=True)
            clone = changes.save()

        self.save_action(
            user=request.user,
            description=f"cloned Sche-Job-{source.cjid} into Sche-Job-{clone.cjid}.",
            project=source.spider.project,
        )
        return Response(
            SpiderCronJobSerializer(clone).data, status=status.HTTP_201_CREATED
        )
