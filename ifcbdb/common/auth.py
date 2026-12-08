from django.contrib.auth.models import User, Group
from django.db.models import Q

import waffle

from dashboard.models import Access, Dataset, Team, TeamDataset, TeamUser
from .constants import TeamRoles, Features

# At the moment, this is simply a wrapper around the superadmin flag. In the future, this, and possibly other
#   methods, will be used to determine access rules based on which teams a user is associated with and what
#   their assigned role is for that team
def is_admin(user):
    if not user.is_authenticated:
        return False

    return user.is_superuser

# This is a wrapper for checking on whether the user has full access to bins, datasets without the need to be associated
#   with them as either a captain or team
def has_admin_access(user):
    if not user.is_authenticated:
        return False

    return user.is_superuser or user.is_staff

def can_manage_teams(user):
    if not user.is_authenticated:
        return False

    if user.is_superuser or user.is_staff:
        return True

    # Team captains have limited access to the admin to manage their own teams
    return has_team_roles(user, [TeamRoles.CAPTAIN, ])

def can_manage_datasets(user):
    if not user.is_authenticated:
        return False

    if user.is_superuser or user.is_staff:
        return True

    # Team captains have limited access to the admin to manage their own datasets
    return has_team_roles(user, [TeamRoles.CAPTAIN, TeamRoles.MANAGER, ])

def can_manage_metadata(user):
    if not user.is_authenticated:
        return False

    if user.is_superuser or user.is_staff:
        return True

    # Team captains have limited access to the admin to manage their own metadata
    return has_team_roles(user, [TeamRoles.CAPTAIN, TeamRoles.MANAGER, ])

def can_manage_bins(user):
    if not user.is_authenticated:
        return False

    if user.is_superuser or user.is_staff:
        return True

    # Team captains and managers have limited access to the admin to manage their own bins
    return has_team_roles(user, [TeamRoles.CAPTAIN, TeamRoles.MANAGER, ])

def can_access_settings(user):
    if not user.is_authenticated:
        return False

    if user.is_superuser or user.is_staff:
        return True

    return has_team_roles(user, [TeamRoles.CAPTAIN, TeamRoles.MANAGER ])

def has_team_roles(user, roles):
    role_values = [role.value for role in roles]

    return TeamUser.objects \
        .filter(user=user) \
        .filter(role_id__in=role_values) \
        .exists()

# These are teams that the user are associated with and can edit
def get_manageable_teams(user):
    if not user.is_authenticated:
        return []

    if user.is_superuser or user.is_staff:
        return Team.objects.all()

    return Team.objects \
        .filter(teamuser__user=user, teamuser__role_id__in=[TeamRoles.CAPTAIN.value, ]) \
        .distinct()

# These are any teams the user is associated with
def get_associated_teams(user):
    if not user.is_authenticated:
        return []

    if user.is_superuser or user.is_staff:
        return Team.objects.all()

    roles = [TeamRoles.CAPTAIN.value, TeamRoles.MANAGER.value, ]
    return Team.objects \
        .filter(teamuser__user=user, teamuser__role_id__in=roles) \
        .distinct()

def get_associated_datasets(user, exclude_inactive=True):
    if not user.is_authenticated:
        return []

    datasets = Dataset.objects.all()

    if exclude_inactive:
        datasets = datasets.exclude(is_active=False)

    if user.is_superuser or user.is_staff:
        return datasets

    teams = get_associated_teams(user)

    dataset_ids = TeamDataset.objects \
        .filter(team__in=teams) \
        .values_list("dataset_id", flat=True)

    return datasets.filter(id__in=dataset_ids)

def can_update_bin(user, bin):
    if not user.is_authenticated or not bin:
        return False

    if user.is_superuser or user.is_staff:
        return True

    return Team.objects \
        .filter(pk=bin.team_id) \
        .filter(teamuser__user=user) \
        .filter(teamuser__role_id__in=[TeamRoles.CAPTAIN.value, TeamRoles.MANAGER.value]) \
        .exists()

# The read-level access rules for datasets and bins. Each record's access value determines who is
#   allowed to view it: public data is visible to everyone, private data requires an authenticated
#   user, and restricted data requires an authenticated member of the record's team. Any team role is
#   enough to view data, which is less privileged than managing it. Restricted data with no team,
#   or when the teams feature is disabled, behaves as if it were private. Admins (superusers and
#   staff) can always view everything
def teams_feature_enabled():
    return waffle.switch_is_active(Features.TEAMS.value)

def user_team_ids(user):
    # All teams the user is associated with, regardless of their role
    return list(Team.objects \
        .filter(teamuser__user=user) \
        .values_list("id", flat=True))

def can_view_dataset(user, dataset):
    if not dataset:
        return False

    # Admins (superusers and staff) can always view everything
    if user and (user.is_superuser or user.is_staff):
        return True

    if dataset.access == Access.PUBLIC:
        return True

    # Private and restricted data both require an authenticated user
    if not user or not user.is_authenticated:
        return False

    if dataset.access == Access.PRIVATE:
        return True

    # A restricted dataset is visible to members of any of its teams. By convention a dataset is
    #   associated with a single team, but a dataset with no team behaves as if it were private
    if not teams_feature_enabled() or not dataset.teams.exists():
        return True

    return dataset.teams \
        .filter(teamuser__user=user) \
        .exists()

def can_view_bin(user, bin):
    if not bin:
        return False

    if user and (user.is_superuser or user.is_staff):
        return True

    if bin.access == Access.PUBLIC:
        return True

    if not user or not user.is_authenticated:
        return False

    if bin.access == Access.PRIVATE:
        return True

    # A restricted bin is visible to members of the bin's team; with no team it behaves as if it
    #   were private
    if not teams_feature_enabled() or bin.team_id is None:
        return True

    return TeamUser.objects \
        .filter(user=user) \
        .filter(team_id=bin.team_id) \
        .exists()

def visible_datasets_q(user):
    # A Q object matching the datasets the given user is allowed to view; admins get an empty Q,
    #   which matches every dataset
    if user and (user.is_superuser or user.is_staff):
        return Q()

    if not user or not user.is_authenticated:
        return Q(access=Access.PUBLIC)

    q = Q(access__in=[Access.PUBLIC, Access.PRIVATE])

    # When the teams feature is disabled, restricted data behaves as if it were private
    if not teams_feature_enabled():
        return q | Q(access=Access.RESTRICTED)

    # A restricted dataset is visible to members of any of its teams, and with no team it behaves
    #   as if it were private. Subqueries are used, rather than joins over the team dataset
    #   through table, so that a dataset associated with multiple teams cannot produce duplicate
    #   rows in the results
    team_ids = user_team_ids(user)
    user_team_dataset_ids = TeamDataset.objects \
        .filter(team_id__in=team_ids) \
        .values("dataset_id")
    all_team_dataset_ids = TeamDataset.objects.values("dataset_id")

    return q | (Q(access=Access.RESTRICTED) \
        & (Q(pk__in=user_team_dataset_ids) | ~Q(pk__in=all_team_dataset_ids)))

def visible_bins_q(user):
    # A Q object matching the bins the given user is allowed to view; admins get an empty Q,
    #   which matches every bin
    if user and (user.is_superuser or user.is_staff):
        return Q()

    if not user or not user.is_authenticated:
        return Q(access=Access.PUBLIC)

    q = Q(access__in=[Access.PUBLIC, Access.PRIVATE])

    if not teams_feature_enabled():
        return q | Q(access=Access.RESTRICTED)

    # A restricted bin is visible to members of the bin's team; with no team it behaves as if it
    #   were private
    team_ids = user_team_ids(user)

    return q | (Q(access=Access.RESTRICTED) \
        & (Q(team__isnull=True) | Q(team_id__in=team_ids)))

