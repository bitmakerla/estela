import logging

from croniter import croniter
from django.db import transaction
from django.db.models import Q
from rest_framework import serializers

from api.mixins import ActionHandlerMixin
from api.serializers.job_specific import (
    SpiderJobArgSerializer,
    SpiderJobEnvVarSerializer,
    SpiderJobTagSerializer,
)
from core.cronjob import disable_cronjob, enable_cronjob, update_schedule
from core.models import (
    DataStatus,
    SpiderCronJob,
    SpiderJobArg,
    SpiderJobEnvVar,
    SpiderJobTag,
)

logger = logging.getLogger(__name__)


class SpiderCronJobSerializer(serializers.ModelSerializer):
    cargs = SpiderJobArgSerializer(
        many=True, required=False, help_text="Cron job arguments."
    )
    cenv_vars = SpiderJobEnvVarSerializer(
        many=True, required=False, help_text="Cron job env variables."
    )
    ctags = SpiderJobTagSerializer(
        many=True, required=False, help_text="Cron job tags."
    )
    name = serializers.CharField(
        required=False, read_only=True, help_text="Unique cron job name."
    )
    spider = serializers.SerializerMethodField("get_spider")

    class Meta:
        model = SpiderCronJob
        fields = (
            "cjid",
            "spider",
            "created",
            "name",
            "cargs",
            "cenv_vars",
            "ctags",
            "schedule",
            "status",
            "unique_collection",
            "data_status",
            "data_expiry_days",
            "resource_tier",
        )

    def get_spider(self, instance):
        return {"sid": instance.spider.sid, "name": instance.spider.name}


class SpiderCronJobCreateSerializer(serializers.ModelSerializer):
    cargs = SpiderJobArgSerializer(
        many=True, required=False, help_text="Cron job arguments."
    )
    cenv_vars = SpiderJobEnvVarSerializer(
        many=True, required=False, help_text="Cron job env variables."
    )
    ctags = SpiderJobTagSerializer(
        many=True, required=False, help_text="Cron job tags."
    )
    data_status = serializers.ChoiceField(
        choices=DataStatus.JOB_LEVEL_OPTIONS, required=True, help_text="Data status."
    )
    data_expiry_days = serializers.IntegerField(
        required=True, help_text="Days before data expires."
    )
    name = serializers.CharField(
        required=False, read_only=True, help_text="Unique cron job name."
    )

    def validate(self, attrs):
        attrs = super(SpiderCronJobCreateSerializer, self).validate(attrs)
        if not croniter.is_valid(attrs.get("schedule", "")):
            raise serializers.ValidationError(
                {"schedule": "Value is not a valid cron schedule."}
            )
        return attrs

    class Meta:
        model = SpiderCronJob
        fields = (
            "cjid",
            "name",
            "cargs",
            "cenv_vars",
            "ctags",
            "schedule",
            "unique_collection",
            "data_expiry_days",
            "data_status",
            "resource_tier",
        )

    def create(self, validated_data):
        args_data = validated_data.pop("cargs", [])
        env_vars_data = validated_data.pop("cenv_vars", [])
        tags_data = validated_data.pop("ctags", [])

        cronjob = SpiderCronJob.objects.create(**validated_data)
        for arg in args_data:
            SpiderJobArg.objects.create(cronjob=cronjob, **arg)

        for env_var in env_vars_data:
            evid = env_var.pop("evid", None)
            if evid:
                source = SpiderJobEnvVar.objects.filter(evid=evid).first()
                if source:
                    SpiderJobEnvVar.objects.create(
                        cronjob=cronjob,
                        name=source.name,
                        value=source.value,
                        masked=source.masked,
                    )
                    continue
                logger.warning(
                    "evid=%s not found when creating env var '%s' for cronjob %s — skipping.",
                    evid, env_var.get("name"), cronjob.cjid,
                )
                continue
            SpiderJobEnvVar.objects.create(cronjob=cronjob, **env_var)

        for tag_data in tags_data:
            tag, _ = SpiderJobTag.objects.get_or_create(**tag_data)
            cronjob.ctags.add(tag)

        cronjob.save()

        return cronjob


class SpiderCronJobEnvVarUpdateSerializer(serializers.Serializer):
    evid = serializers.IntegerField(
        required=False,
        allow_null=True,
        help_text=(
            "Id of an env variable of this cron job, its spider or its project. "
            "Without a value, its value is kept: so a masked variable stays as it is."
        ),
    )
    name = serializers.CharField(max_length=1000, help_text="Env variable name.")
    value = serializers.CharField(
        max_length=12000,
        required=False,
        allow_null=True,
        help_text="Env variable value. Leave it out to keep the value of evid.",
    )
    masked = serializers.BooleanField(
        required=False, allow_null=True, help_text="Whether the value is masked."
    )


class SpiderCronJobUpdateSerializer(
    serializers.ModelSerializer,
    ActionHandlerMixin,
):
    cargs = SpiderJobArgSerializer(
        many=True,
        required=False,
        help_text="Cron job arguments. When sent, they replace the current ones.",
    )
    cenv_vars = SpiderCronJobEnvVarUpdateSerializer(
        many=True,
        required=False,
        help_text="Cron job env variables. When sent, they replace the current ones.",
    )
    ctags = SpiderJobTagSerializer(
        many=True,
        required=False,
        help_text="Cron job tags. When sent, they replace the current ones.",
    )

    def validate(self, attrs):
        attrs = super(SpiderCronJobUpdateSerializer, self).validate(attrs)
        if "schedule" in attrs and not croniter.is_valid(attrs.get("schedule")):
            raise serializers.ValidationError(
                {"schedule": "Value is not a valid cron schedule."}
            )
        for field in ("cargs", "cenv_vars"):
            names = [item["name"] for item in attrs.get(field) or []]
            repeated = sorted({name for name in names if names.count(name) > 1})
            if repeated:
                raise serializers.ValidationError(
                    {field: f"Repeated names: {', '.join(repeated)}."}
                )
        return attrs

    class Meta:
        model = SpiderCronJob
        fields = (
            "cjid",
            "status",
            "schedule",
            "unique_collection",
            "data_status",
            "data_expiry_days",
            "resource_tier",
            "cargs",
            "cenv_vars",
            "ctags",
        )

    def to_representation(self, instance):
        if isinstance(instance, dict):
            instance = instance["object"]
        ret = super().to_representation(instance)
        ret["cenv_vars"] = SpiderJobEnvVarSerializer(
            instance.cenv_vars.all(), many=True
        ).data
        return ret

    def _env_vars(self, cronjob, items):
        """The cron job's new env variables, as (name, value, masked).

        An item with a value sets it. An item with only an evid keeps the value
        of that variable, which must belong to this cron job, its spider or its
        project; a masked value stays masked, since nobody has seen it.
        """
        spider = cronjob.spider
        env_vars = []
        for item in items:
            value = item.get("value")
            masked = item.get("masked")
            if value is not None:
                env_vars.append((item["name"], value, bool(masked)))
                continue
            source = None
            if item.get("evid"):
                source = (
                    SpiderJobEnvVar.objects.filter(evid=item["evid"])
                    .filter(
                        Q(cronjob=cronjob)
                        | Q(spider=spider)
                        | Q(project=spider.project)
                    )
                    .first()
                )
            if source is None:
                raise serializers.ValidationError(
                    {
                        "cenv_vars": (
                            f"{item['name']}: give a value, or the evid of a "
                            "variable of this cron job, its spider or its project."
                        )
                    }
                )
            env_vars.append(
                (item["name"], source.value, source.masked or bool(masked))
            )
        return env_vars

    def update(self, instance, validated_data):
        user = instance["user"]
        instance = instance["object"]
        status = validated_data.get("status", "")
        schedule = validated_data.get("schedule", "")
        unique_collection = validated_data.get("unique_collection", False)
        data_status = validated_data.get("data_status", "")
        data_expiry_days = int(validated_data.get("data_expiry_days", 1))
        name = instance.name
        sche_job = f"Sche-Job-{instance.cjid}"
        descriptions = []
        changed = []

        with transaction.atomic():
            if "schedule" in validated_data:
                instance.schedule = schedule
                update_schedule(name, schedule)
                descriptions.append(f"changed the schedule of {sche_job}.")
                changed.append("schedule")

            if "status" in validated_data:
                if status == SpiderCronJob.ACTIVE_STATUS:
                    if instance.spider.deleted:
                        raise serializers.ValidationError(
                            {"error": "Cannot enable: spider no longer exists in the project."}
                        )
                    instance.status = status
                    enable_cronjob(name)
                    descriptions.append(f"enabled {sche_job}.")
                    changed.append("status")
                elif status == SpiderCronJob.DISABLED_STATUS:
                    instance.status = status
                    disable_cronjob(name)
                    descriptions.append(f"disabled {sche_job}.")
                    changed.append("status")

            if (
                "unique_collection" in validated_data
                and instance.unique_collection != unique_collection
            ):
                instance.unique_collection = unique_collection
                changed.append("unique collection")

            if "data_status" in validated_data:
                if data_status == DataStatus.PERSISTENT_STATUS:
                    instance.data_status = DataStatus.PERSISTENT_STATUS
                    descriptions.append(
                        f"changed data persistence of {sche_job} to persistent."
                    )
                    changed.append("data persistence")
                elif data_status == DataStatus.PENDING_STATUS and data_expiry_days > 0:
                    instance.data_status = DataStatus.PENDING_STATUS
                    instance.data_expiry_days = data_expiry_days
                    descriptions.append(
                        f"changed data persistence of {sche_job} to {data_expiry_days} days."
                    )
                    changed.append("data persistence")

            if (
                "resource_tier" in validated_data
                and instance.resource_tier != validated_data["resource_tier"]
            ):
                instance.resource_tier = validated_data["resource_tier"]
                descriptions.append(
                    f"changed the resource tier of {sche_job} to {instance.resource_tier}."
                )
                changed.append("resource tier")

            new_args = [(a["name"], a["value"]) for a in validated_data.get("cargs", [])]
            old_args = list(instance.cargs.values_list("name", "value"))
            if "cargs" in validated_data and sorted(new_args) != sorted(old_args):
                instance.cargs.all().delete()
                for arg in validated_data["cargs"]:
                    SpiderJobArg.objects.create(
                        cronjob=instance, name=arg["name"], value=arg["value"]
                    )
                descriptions.append(f"changed the arguments of {sche_job}.")
                changed.append("arguments")

            env_vars = self._env_vars(instance, validated_data.get("cenv_vars", []))
            old_env_vars = list(instance.cenv_vars.values_list("name", "value", "masked"))
            if "cenv_vars" in validated_data and sorted(env_vars) != sorted(old_env_vars):
                instance.cenv_vars.all().delete()
                for env_name, value, masked in env_vars:
                    SpiderJobEnvVar.objects.create(
                        cronjob=instance, name=env_name, value=value, masked=masked
                    )
                descriptions.append(f"changed the environment variables of {sche_job}.")
                changed.append("environment variables")

            new_tags = {t["name"] for t in validated_data.get("ctags", [])}
            old_tags = set(instance.ctags.values_list("name", flat=True))
            if "ctags" in validated_data and new_tags != old_tags:
                tags = [
                    SpiderJobTag.objects.get_or_create(name=tag["name"])[0]
                    for tag in validated_data["ctags"]
                ]
                instance.ctags.set(tags)
                descriptions.append(f"changed the tags of {sche_job}.")
                changed.append("tags")

            instance.save()

        if len(changed) == 1 and descriptions:
            description = descriptions[0]
        elif changed:
            description = f"updated {sche_job}: {', '.join(changed)}."
        else:
            description = ""
        if description and self.context.get("record_activity", True):
            self.save_action(
                user=user,
                description=description,
                project=instance.spider.project,
            )
        return instance


class ProjectCronJobSerializer(serializers.Serializer):
    results = SpiderCronJobSerializer(
        many=True, required=True, help_text="Project Cronjobs."
    )
    count = serializers.IntegerField(required=True, help_text="Project cronjobs count.")
