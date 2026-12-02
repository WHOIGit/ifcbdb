from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from waffle.testutils import override_switch

from common.constants import TeamRoles
from dashboard.models import Team, TeamUser


class UserManagementAccessTests(TestCase):
    def setUp(self):
        self.password = "password"

        self.admin = User.objects.create_superuser("admin", "admin@example.com", self.password)

        self.captain = User.objects.create_user("captain", "captain@example.com", self.password)
        self.member = User.objects.create_user("member", "member@example.com", self.password)
        self.plain = User.objects.create_user("plain", "plain@example.com", self.password)
        self.outsider = User.objects.create_user("outsider", "outsider@example.com", self.password)

        self.team = Team.objects.create(name="team-a", title="Team A")
        TeamUser.objects.create(user=self.captain, team=self.team, role_id=TeamRoles.CAPTAIN.value)
        TeamUser.objects.create(user=self.member, team=self.team, role_id=TeamRoles.USER.value)

        # A team the captain does not belong to; its members must not be visible
        self.other_team = Team.objects.create(name="team-b", title="Team B")
        TeamUser.objects.create(user=self.outsider, team=self.other_team, role_id=TeamRoles.USER.value)

    def dt_usernames(self):
        response = self.client.get(reverse("secure:users_dt"))
        return set(user["username"] for user in response.json()["data"])

    @override_switch("Teams", active=True)
    def test_captain_sees_only_users_on_their_teams(self):
        self.client.login(username="captain", password=self.password)
        self.assertEqual(self.dt_usernames(), {"captain", "member"})

    @override_switch("Teams", active=True)
    def test_captain_has_read_only_access(self):
        self.client.login(username="captain", password=self.password)

        response = self.client.get(reverse("secure:user-management"))
        self.assertEqual(response.status_code, 200)

        response = self.client.get(reverse("secure:edit-user", args=[self.member.id]))
        self.assertEqual(response.status_code, 302)

        response = self.client.post(reverse("secure:delete-user", args=[self.member.id]))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(User.objects.get(pk=self.member.pk).is_active)

    @override_switch("Teams", active=True)
    def test_user_without_captain_or_manager_role_is_denied(self):
        self.client.login(username="plain", password=self.password)

        response = self.client.get(reverse("secure:user-management"))
        self.assertEqual(response.status_code, 302)

        response = self.client.get(reverse("secure:users_dt"))
        self.assertEqual(response.status_code, 403)

    @override_switch("Teams", active=True)
    def test_admin_can_view_new_user_form(self):
        self.client.login(username="admin", password=self.password)
        response = self.client.get(reverse("secure:edit-user", args=[0]))
        self.assertEqual(response.status_code, 200)
