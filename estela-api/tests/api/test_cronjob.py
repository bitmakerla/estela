import json

from django_celery_beat.models import PeriodicTask

from core.models import (
    Activity,
    DataStatus,
    Spider,
    SpiderCronJob,
    SpiderJob,
    SpiderJobEnvVar,
    SpiderJobTag,
)
from core.tasks import launch_job
from tests.base import BaseTestCase


class CronJobTestCase(BaseTestCase):
    """A project, a spider and a cron job with an argument, two env vars and a tag."""

    resource = "cronjob-detail"

    def setUp(self):
        super().setUp()
        self.project = self.user.project_set.create(
            name="test_project", through_defaults={"permission": "OWNER"}
        )
        self.spider = Spider.objects.create(project=self.project, name="test_spider")
        created = self.make_request(
            method="POST",
            resource="cronjob-list",
            url_kwargs={"pid": self.project.pid, "sid": self.spider.sid},
            user=self.user,
            status_code=201,
            data={
                "schedule": "0 5 * * *",
                "cargs": [{"name": "city", "value": "lima"}],
                "cenv_vars": [
                    {"name": "TOKEN", "value": "secret", "masked": True},
                    {"name": "MODE", "value": "fast", "masked": False},
                ],
                "ctags": [{"name": "daily"}],
                "data_status": DataStatus.PERSISTENT_STATUS,
                "data_expiry_days": 1,
            },
        )
        self.cronjob = SpiderCronJob.objects.get(cjid=created["cjid"])
        self.url_kwargs = {
            "pid": self.project.pid,
            "sid": self.spider.sid,
            "cjid": self.cronjob.cjid,
        }

    def tearDown(self):
        PeriodicTask.objects.all().delete()

    def patch(self, data, status_code=200):
        return self.make_request(
            method="PATCH",
            url_kwargs=self.url_kwargs,
            user=self.user,
            data=data,
            status_code=status_code,
        )

    def env_var(self, name):
        return self.cronjob.cenv_vars.get(name=name)


class SpiderCronJobUpdate(CronJobTestCase):
    def test_replace_args_tags_and_tier(self):
        response = self.patch(
            {
                "cargs": [
                    {"name": "city", "value": "cusco"},
                    {"name": "pages", "value": "3"},
                ],
                "ctags": [{"name": "weekly"}],
                "resource_tier": "SMALL",
            }
        )
        self.assertEqual(
            sorted((a["name"], a["value"]) for a in response["cargs"]),
            [("city", "cusco"), ("pages", "3")],
        )
        self.assertEqual(response["ctags"], [{"name": "weekly"}])
        self.assertEqual(response["resource_tier"], "SMALL")
        self.cronjob.refresh_from_db()
        self.assertEqual(self.cronjob.cargs.count(), 2)
        self.assertEqual(
            list(self.cronjob.ctags.values_list("name", flat=True)), ["weekly"]
        )
        self.assertEqual(self.cronjob.resource_tier, "SMALL")

    def test_empty_list_clears(self):
        self.patch({"cargs": [], "ctags": []})
        self.assertFalse(self.cronjob.cargs.exists())
        self.assertFalse(self.cronjob.ctags.exists())

    def test_fields_not_sent_are_kept(self):
        self.patch({"schedule": "0 6 * * *"})
        self.assertEqual(self.cronjob.cargs.get().value, "lima")
        self.assertEqual(self.cronjob.cenv_vars.count(), 2)
        self.assertEqual(self.cronjob.ctags.get().name, "daily")

    def test_env_vars_keep_masked_value_by_evid(self):
        token = self.env_var("TOKEN")
        response = self.patch(
            {
                "cenv_vars": [
                    {"evid": token.evid, "name": "TOKEN"},
                    {"name": "REGION", "value": "pe", "masked": False},
                ]
            }
        )
        self.assertEqual(
            sorted(self.cronjob.cenv_vars.values_list("name", "value", "masked")),
            [("REGION", "pe", False), ("TOKEN", "secret", True)],
        )
        returned = {ev["name"]: ev for ev in response["cenv_vars"]}
        self.assertIsNone(returned["TOKEN"]["value"])
        self.assertEqual(returned["REGION"]["value"], "pe")

    def test_masked_value_cannot_be_unmasked_without_a_new_value(self):
        token = self.env_var("TOKEN")
        self.patch(
            {"cenv_vars": [{"evid": token.evid, "name": "TOKEN", "masked": False}]}
        )
        self.assertTrue(self.env_var("TOKEN").masked)

    def test_env_var_new_value_replaces(self):
        token = self.env_var("TOKEN")
        self.patch(
            {
                "cenv_vars": [
                    {
                        "evid": token.evid,
                        "name": "TOKEN",
                        "value": "new",
                        "masked": True,
                    }
                ]
            }
        )
        self.assertEqual(self.env_var("TOKEN").value, "new")

    def test_env_var_from_spider_by_evid(self):
        spider_var = SpiderJobEnvVar.objects.create(
            spider=self.spider, name="KEY", value="spider-secret", masked=True
        )
        self.patch({"cenv_vars": [{"evid": spider_var.evid, "name": "KEY"}]})
        copied = self.env_var("KEY")
        self.assertEqual(copied.value, "spider-secret")
        self.assertTrue(copied.masked)
        self.assertNotEqual(copied.evid, spider_var.evid)

    def test_env_var_of_another_project_is_refused(self):
        other = self.user.project_set.create(
            name="other", through_defaults={"permission": "OWNER"}
        )
        foreign = SpiderJobEnvVar.objects.create(
            project=other, name="KEY", value="not-yours", masked=True
        )
        self.patch(
            {"cenv_vars": [{"evid": foreign.evid, "name": "KEY"}]}, status_code=400
        )
        self.assertEqual(self.cronjob.cenv_vars.count(), 2)

    def test_env_var_without_value_or_evid_is_refused(self):
        self.patch({"cenv_vars": [{"name": "KEY"}]}, status_code=400)
        self.assertEqual(self.cronjob.cenv_vars.count(), 2)

    def test_repeated_names_are_refused(self):
        self.patch(
            {"cargs": [{"name": "a", "value": "1"}, {"name": "a", "value": "2"}]},
            status_code=400,
        )
        self.assertEqual(self.cronjob.cargs.get().value, "lima")

    def test_activity(self):
        self.patch({"cargs": []})
        self.assertEqual(
            Activity.objects.latest("created").description,
            f"changed the arguments of Sche-Job-{self.cronjob.cjid}.",
        )
        # The web sends every field: only what changed is named.
        token = self.env_var("TOKEN")
        self.patch(
            {
                "cargs": [{"name": "pages", "value": "3"}],
                "ctags": [],
                "unique_collection": True,
                "resource_tier": self.cronjob.resource_tier,
                "cenv_vars": [
                    {"evid": token.evid, "name": "TOKEN"},
                    {"name": "MODE", "value": "fast", "masked": False},
                ],
            }
        )
        self.assertEqual(
            Activity.objects.latest("created").description,
            f"updated Sche-Job-{self.cronjob.cjid}: unique collection, arguments, tags.",
        )
        count = Activity.objects.count()
        self.patch({"cargs": [{"name": "pages", "value": "3"}], "ctags": []})
        self.assertEqual(Activity.objects.count(), count)

    def test_next_run_uses_the_edited_cronjob(self):
        """The periodic task keeps what the cron job had when it was created;
        the job it launches must have what the cron job has now."""
        token = self.env_var("TOKEN")
        self.patch(
            {
                "cargs": [{"name": "city", "value": "cusco"}],
                "ctags": [{"name": "weekly"}],
                "cenv_vars": [{"evid": token.evid, "name": "TOKEN"}],
                "data_status": DataStatus.PENDING_STATUS,
                "data_expiry_days": 7,
                "resource_tier": "SMALL",
            }
        )
        task = PeriodicTask.objects.get(name=self.cronjob.name)
        launch_job(*json.loads(task.args))

        job = SpiderJob.objects.get(cronjob=self.cronjob)
        self.assertEqual(
            list(job.args.values_list("name", "value")), [("city", "cusco")]
        )
        self.assertEqual(list(job.tags.values_list("name", flat=True)), ["weekly"])
        self.assertEqual(
            list(job.env_vars.values_list("name", "value")), [("TOKEN", "secret")]
        )
        self.assertEqual(job.data_status, DataStatus.PENDING_STATUS)
        self.assertEqual(job.data_expiry_days, 7)
        self.assertEqual(job.resource_tier, "SMALL")


class ProjectCronJobFilters(BaseTestCase):
    resource = "project-cronjobs"

    def setUp(self):
        super().setUp()
        self.project = self.user.project_set.create(
            name="daas", through_defaults={"permission": "OWNER"}
        )
        vtex = Spider.objects.create(project=self.project, name="vtex")
        shopify = Spider.objects.create(project=self.project, name="shopify")
        self.vtex_dia = self.cron(vtex, args={"store": "dia"}, tags=["ps-daas"])
        self.vtex_exito = self.cron(
            vtex, args={"store": "exito"}, tags=["ps-daas", "weekly"]
        )
        self.shopify = self.cron(shopify, args={}, tags=["ps-daas"], status="DISABLED")
        self.spiders = {"vtex": vtex, "shopify": shopify}

    def cron(self, spider, args, tags, status="ACTIVE"):
        cron = SpiderCronJob.objects.create(
            spider=spider, schedule="0 5 * * *", status=status
        )
        for name, value in args.items():
            cron.cargs.create(name=name, value=value)
        for tag in tags:
            cron.ctags.add(SpiderJobTag.objects.get_or_create(name=tag)[0])
        return cron

    def ids(self, **params):
        response = self.make_request(
            method="GET",
            url_kwargs={"pid": self.project.pid},
            user=self.user,
            params={"page": 1, "page_size": 50, **params},
        )
        return sorted(c["cjid"] for c in response["results"]), response["count"]

    def test_no_filter_lists_all(self):
        self.assertEqual(self.ids()[1], 3)

    def test_search_by_spider_argument_tag_and_id(self):
        self.assertEqual(
            self.ids(search="VTEX")[0],
            sorted([self.vtex_dia.cjid, self.vtex_exito.cjid]),
        )
        self.assertEqual(self.ids(search="exito"), ([self.vtex_exito.cjid], 1))
        self.assertEqual(self.ids(search="weekly"), ([self.vtex_exito.cjid], 1))
        self.assertEqual(
            self.ids(search=str(self.shopify.cjid))[0], [self.shopify.cjid]
        )
        self.assertEqual(
            self.ids(search=f"Sche-Job-{self.shopify.cjid}")[0], [self.shopify.cjid]
        )

    def test_a_cron_matching_twice_is_counted_once(self):
        # "ps-daas" matches a tag of every cron job, and vtex_exito has two tags.
        self.assertEqual(self.ids(search="daas")[1], 3)

    def test_status_and_spider(self):
        self.assertEqual(self.ids(status="DISABLED"), ([self.shopify.cjid], 1))
        self.assertEqual(self.ids(spider=self.spiders["vtex"].sid)[1], 2)
        self.assertEqual(
            self.ids(spider=self.spiders["vtex"].sid, search="dia"),
            ([self.vtex_dia.cjid], 1),
        )

    def test_bad_status_is_refused(self):
        self.make_request(
            method="GET",
            url_kwargs={"pid": self.project.pid},
            user=self.user,
            params={"page": 1, "page_size": 10, "status": "PAUSED"},
            status_code=400,
        )


class SpiderCronJobClone(CronJobTestCase):
    def clone(self, data=None, status_code=201):
        return self.make_request(
            method="POST",
            resource="cronjob-clone",
            url_kwargs=self.url_kwargs,
            user=self.user,
            data=data or {},
            status_code=status_code,
        )

    def test_clone_copies_everything(self):
        response = self.clone()
        clone = SpiderCronJob.objects.get(cjid=response["cjid"])
        self.assertNotEqual(clone.cjid, self.cronjob.cjid)
        self.assertEqual(clone.schedule, "0 5 * * *")
        self.assertEqual(clone.status, SpiderCronJob.ACTIVE_STATUS)
        self.assertEqual(
            list(clone.cargs.values_list("name", "value")), [("city", "lima")]
        )
        self.assertEqual(
            sorted(clone.cenv_vars.values_list("name", "value", "masked")),
            [("MODE", "fast", False), ("TOKEN", "secret", True)],
        )
        self.assertEqual(list(clone.ctags.values_list("name", flat=True)), ["daily"])
        self.assertTrue(PeriodicTask.objects.get(name=clone.name).enabled)
        # The source is untouched.
        self.assertEqual(self.cronjob.cargs.get().value, "lima")
        self.assertEqual(
            Activity.objects.latest("created").description,
            f"cloned Sche-Job-{self.cronjob.cjid} into Sche-Job-{clone.cjid}.",
        )

    def test_clone_with_changes_keeps_source_secrets_by_evid(self):
        token = self.env_var("TOKEN")
        response = self.clone(
            {
                "schedule": "0 9 * * 1",
                "cargs": [{"name": "city", "value": "cusco"}],
                "cenv_vars": [{"evid": token.evid, "name": "TOKEN"}],
                "status": "DISABLED",
                "resource_tier": "SMALL",
            }
        )
        clone = SpiderCronJob.objects.get(cjid=response["cjid"])
        self.assertEqual(clone.schedule, "0 9 * * 1")
        self.assertEqual(clone.status, SpiderCronJob.DISABLED_STATUS)
        self.assertEqual(clone.resource_tier, "SMALL")
        self.assertEqual(list(clone.cargs.values_list("value", flat=True)), ["cusco"])
        self.assertEqual(
            list(clone.cenv_vars.values_list("name", "value", "masked")),
            [("TOKEN", "secret", True)],
        )
        task = PeriodicTask.objects.get(name=clone.name)
        self.assertFalse(task.enabled)
        self.assertEqual(task.crontab.day_of_week, "1")
        # The source keeps its own variables.
        self.assertEqual(self.cronjob.cenv_vars.count(), 2)

    def test_invalid_changes_create_nothing(self):
        count = SpiderCronJob.objects.count()
        self.clone({"schedule": "not a cron"}, status_code=400)
        self.clone({"cenv_vars": [{"name": "X"}]}, status_code=400)
        self.assertEqual(SpiderCronJob.objects.count(), count)
        self.assertEqual(PeriodicTask.objects.count(), 1)

    def test_clone_runs_with_its_own_values(self):
        response = self.clone({"cargs": [{"name": "city", "value": "piura"}]})
        clone = SpiderCronJob.objects.get(cjid=response["cjid"])
        task = PeriodicTask.objects.get(name=clone.name)
        launch_job(*json.loads(task.args))
        job = SpiderJob.objects.get(cronjob=clone)
        self.assertEqual(list(job.args.values_list("value", flat=True)), ["piura"])
        self.assertEqual(
            list(job.env_vars.values_list("name", flat=True)), ["TOKEN", "MODE"]
        )
