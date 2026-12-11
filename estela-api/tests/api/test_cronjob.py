import json

from django_celery_beat.models import PeriodicTask

from core.models import (
    Activity,
    DataStatus,
    Spider,
    SpiderCronJob,
    SpiderJob,
    SpiderJobEnvVar,
)
from core.tasks import launch_job
from tests.base import BaseTestCase


class SpiderCronJobUpdate(BaseTestCase):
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
