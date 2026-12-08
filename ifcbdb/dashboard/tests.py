from django.contrib.auth.models import AnonymousUser, User
from django.test import TestCase
from django.utils import timezone
from waffle.testutils import override_switch

from common import auth
from .models import Access, Bin, Dataset, Team, TeamDataset, TeamUser


class AccessFieldTests(TestCase):
    # The access field must default to public so that adding it does not change the
    #   visibility of any existing or newly created data

    def test_access_values(self):
        self.assertEqual(Access.PUBLIC, "public")
        self.assertEqual(Access.RESTRICTED, "restricted")
        self.assertEqual(Access.PRIVATE, "private")

    def test_new_dataset_defaults_to_public_access(self):
        dataset = Dataset.objects.create(name="access-defaults", title="Access defaults test")

        self.assertEqual(dataset.access, Access.PUBLIC)

    def test_new_bin_defaults_to_public_access(self):
        now = timezone.now()
        bin = Bin.objects.create(
            pid="D20260101T000000_IFCB001",
            timestamp=now,
            sample_time=now,
        )

        self.assertEqual(bin.access, Access.PUBLIC)


@override_switch("Teams", active=True)
class AccessRuleTests(TestCase):
    # The truth table for the read-level access rules in common.auth: every combination of
    #   access value (public, restricted, private) and user type (anonymous, authenticated
    #   non-member, team member, staff, superuser), for both the object-level checks and the
    #   query filters

    def setUp(self):
        self.anonymous = AnonymousUser()

        self.regular = User.objects.create_user("regular", password="pw")
        self.staff = User.objects.create_user("staff", password="pw", is_staff=True)
        self.superuser = User.objects.create_user("superuser", password="pw", is_superuser=True)

        self.team = Team.objects.create(name="alpha")
        self.other_team = Team.objects.create(name="beta")

        # The team member has the lowest possible team role; viewing restricted data must not
        #   require being a captain or a manager
        self.member = User.objects.create_user("member", password="pw")
        TeamUser.objects.create(user=self.member, team=self.team)

        self.outsider = User.objects.create_user("outsider", password="pw")
        TeamUser.objects.create(user=self.outsider, team=self.other_team)

        now = timezone.now()

        def create_bin(pid, access, team=None):
            return Bin.objects.create(pid=pid, timestamp=now, sample_time=now, access=access, team=team)

        self.bin_public = create_bin("D20260101T000001_IFCB001", Access.PUBLIC)
        self.bin_private = create_bin("D20260101T000002_IFCB001", Access.PRIVATE)
        self.bin_restricted = create_bin("D20260101T000003_IFCB001", Access.RESTRICTED, team=self.team)
        self.bin_restricted_other_team = create_bin("D20260101T000004_IFCB001", Access.RESTRICTED, team=self.other_team)
        self.bin_restricted_no_team = create_bin("D20260101T000005_IFCB001", Access.RESTRICTED)

        def create_dataset(name, access, team=None):
            dataset = Dataset.objects.create(name=name, title=name, access=access)
            if team is not None:
                TeamDataset.objects.create(dataset=dataset, team=team)
            return dataset

        self.dataset_public = create_dataset("ds-public", Access.PUBLIC)
        self.dataset_private = create_dataset("ds-private", Access.PRIVATE)
        self.dataset_restricted = create_dataset("ds-restricted", Access.RESTRICTED, team=self.team)
        self.dataset_restricted_other_team = create_dataset("ds-restricted-other", Access.RESTRICTED, team=self.other_team)
        self.dataset_restricted_no_team = create_dataset("ds-restricted-no-team", Access.RESTRICTED)

    def label(self, user):
        return user.username or "anonymous"

    def test_can_view_bin(self):
        cases = [
            # Public bins are visible to everyone
            (self.anonymous, self.bin_public, True),
            (self.regular, self.bin_public, True),

            # Private bins require an authenticated user
            (self.anonymous, self.bin_private, False),
            (self.regular, self.bin_private, True),

            # Restricted bins require membership in the bin's team. A restricted bin with no
            #   team behaves as if it were private
            (self.anonymous, self.bin_restricted, False),
            (self.regular, self.bin_restricted, False),
            (self.member, self.bin_restricted, True),
            (self.outsider, self.bin_restricted, False),
            (self.anonymous, self.bin_restricted_no_team, False),
            (self.regular, self.bin_restricted_no_team, True),

            # Restricted bins in other teams are only visible to their members
            (self.member, self.bin_restricted_other_team, False),
            (self.outsider, self.bin_restricted_other_team, True),

            # Staff and superusers can always view everything
            (self.staff, self.bin_private, True),
            (self.staff, self.bin_restricted, True),
            (self.superuser, self.bin_restricted_other_team, True),
        ]

        for user, bin, expected in cases:
            with self.subTest(user=self.label(user), bin=bin.pid):
                self.assertEqual(auth.can_view_bin(user, bin), expected)

    def test_can_view_dataset(self):
        cases = [
            (self.anonymous, self.dataset_public, True),
            (self.regular, self.dataset_public, True),

            (self.anonymous, self.dataset_private, False),
            (self.regular, self.dataset_private, True),

            (self.anonymous, self.dataset_restricted, False),
            (self.regular, self.dataset_restricted, False),
            (self.member, self.dataset_restricted, True),
            (self.outsider, self.dataset_restricted, False),
            (self.anonymous, self.dataset_restricted_no_team, False),
            (self.regular, self.dataset_restricted_no_team, True),

            (self.member, self.dataset_restricted_other_team, False),
            (self.outsider, self.dataset_restricted_other_team, True),

            (self.staff, self.dataset_private, True),
            (self.staff, self.dataset_restricted, True),
            (self.superuser, self.dataset_restricted_other_team, True),
        ]

        for user, dataset, expected in cases:
            with self.subTest(user=self.label(user), dataset=dataset.name):
                self.assertEqual(auth.can_view_dataset(user, dataset), expected)

    def test_handles_a_missing_user(self):
        self.assertTrue(auth.can_view_bin(None, self.bin_public))
        self.assertFalse(auth.can_view_bin(None, self.bin_private))
        self.assertFalse(auth.can_view_dataset(None, self.dataset_private))

    def test_visible_bins_q(self):
        all_pids = {
            self.bin_public.pid,
            self.bin_private.pid,
            self.bin_restricted.pid,
            self.bin_restricted_other_team.pid,
            self.bin_restricted_no_team.pid,
        }

        cases = [
            (self.anonymous, {self.bin_public.pid}),
            (None, {self.bin_public.pid}),
            (self.regular, {self.bin_public.pid, self.bin_private.pid, self.bin_restricted_no_team.pid}),
            (self.member, {self.bin_public.pid, self.bin_private.pid, self.bin_restricted.pid, self.bin_restricted_no_team.pid}),
            (self.outsider, {self.bin_public.pid, self.bin_private.pid, self.bin_restricted_other_team.pid, self.bin_restricted_no_team.pid}),
            (self.staff, all_pids),
            (self.superuser, all_pids),
        ]

        for user, expected_pids in cases:
            with self.subTest(user=self.label(user) if user else "none"):
                pids = set(Bin.objects.filter(auth.visible_bins_q(user)).values_list("pid", flat=True))
                self.assertEqual(pids, expected_pids)

    def test_visible_datasets_q(self):
        all_names = {
            self.dataset_public.name,
            self.dataset_private.name,
            self.dataset_restricted.name,
            self.dataset_restricted_other_team.name,
            self.dataset_restricted_no_team.name,
        }

        cases = [
            (self.anonymous, {self.dataset_public.name}),
            (None, {self.dataset_public.name}),
            (self.regular, {self.dataset_public.name, self.dataset_private.name, self.dataset_restricted_no_team.name}),
            (self.member, {self.dataset_public.name, self.dataset_private.name, self.dataset_restricted.name, self.dataset_restricted_no_team.name}),
            (self.outsider, {self.dataset_public.name, self.dataset_private.name, self.dataset_restricted_other_team.name, self.dataset_restricted_no_team.name}),
            (self.staff, all_names),
            (self.superuser, all_names),
        ]

        for user, expected_names in cases:
            with self.subTest(user=self.label(user) if user else "none"):
                names = set(Dataset.objects.filter(auth.visible_datasets_q(user)).values_list("name", flat=True))
                self.assertEqual(names, expected_names)


@override_switch("Teams", active=False)
class AccessRuleTeamsDisabledTests(TestCase):
    # When the teams feature is disabled, restricted data behaves as if it were private

    def setUp(self):
        self.anonymous = AnonymousUser()
        self.regular = User.objects.create_user("regular", password="pw")

        self.team = Team.objects.create(name="alpha")

        now = timezone.now()
        self.bin_restricted = Bin.objects.create(
            pid="D20260101T000006_IFCB001", timestamp=now, sample_time=now,
            access=Access.RESTRICTED, team=self.team)
        self.dataset_restricted = Dataset.objects.create(
            name="ds-restricted", title="ds-restricted", access=Access.RESTRICTED)
        TeamDataset.objects.create(dataset=self.dataset_restricted, team=self.team)

    def test_restricted_behaves_as_private(self):
        self.assertFalse(auth.can_view_bin(self.anonymous, self.bin_restricted))
        self.assertFalse(auth.can_view_dataset(self.anonymous, self.dataset_restricted))

        self.assertTrue(auth.can_view_bin(self.regular, self.bin_restricted))
        self.assertTrue(auth.can_view_dataset(self.regular, self.dataset_restricted))

    def test_visible_queries_treat_restricted_as_private(self):
        self.assertEqual(set(Bin.objects.filter(auth.visible_bins_q(self.anonymous)).values_list("pid", flat=True)), set())
        self.assertEqual(set(Bin.objects.filter(auth.visible_bins_q(self.regular)).values_list("pid", flat=True)), {self.bin_restricted.pid})

        self.assertEqual(set(Dataset.objects.filter(auth.visible_datasets_q(self.anonymous)).values_list("name", flat=True)), set())
        self.assertEqual(set(Dataset.objects.filter(auth.visible_datasets_q(self.regular)).values_list("name", flat=True)), {self.dataset_restricted.name})
