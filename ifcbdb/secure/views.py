import json
import csv
from datetime import timedelta
from io import BytesIO
from itertools import groupby
from operator import attrgetter
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User, Group
from django.db.models import Count
from django import forms
from django.utils import timezone
from django.views.decorators.http import require_POST, require_GET
from django.http import JsonResponse, Http404, HttpResponseForbidden, HttpResponse, StreamingHttpResponse
from django.shortcuts import render, get_object_or_404, redirect, reverse

import pandas as pd

from dashboard.models import Dataset, Instrument, DataDirectory, Tag, TagEvent, Bin, Comment, AppSettings, Team, \
    TeamUser, TeamDataset, TeamRole, bin_query, bin_management_query, ReservedDatasetName
from .forms import DatasetForm, InstrumentForm, DirectoryForm, MetadataUploadForm, AppSettingsForm, TagForm, \
    MergeTagForm, UserForm, TeamForm, BinSearchForm, BinActionForm, ApiKeyForm, EditApiKeyForm, ProfileForm

from dashboard.accession import export_metadata
from common import auth
from common.constants import Features, TeamRoles, BinManagementActions, BIN_ID_COLUMNS, ADD_DATASET_COLUMNS, REMOVE_DATASET_COLUMNS, \
BinManagementDatasetFilters, BinManagementTeamFilters

from api.models import ApiKey


from django.core.cache import cache
from celery.result import AsyncResult
import waffle
from waffle.decorators import waffle_switch


@login_required
def index(request):
    if not auth.can_access_settings(request.user):
        return redirect("/")

    can_manage_teams = auth.can_manage_teams(request.user)
    can_manage_datasets = auth.can_manage_datasets(request.user)
    can_manage_metadata = auth.can_manage_metadata(request.user)
    can_manage_bins = auth.can_manage_bins(request.user)
    has_settings_to_manage = request.user.is_superuser or can_manage_teams or can_manage_datasets or \
        can_manage_metadata or can_manage_bins

    return render(request, 'secure/index.html', {
        "has_settings_to_manage": has_settings_to_manage,
        "can_manage_teams": can_manage_teams,
        "can_manage_datasets": can_manage_datasets,
        "can_manage_metadata": can_manage_metadata,
        "can_manage_bins": can_manage_bins,
    })


@login_required
def dataset_management(request):
    if not auth.can_manage_datasets(request.user):
        return redirect(reverse("secure:index"))

    form = DatasetForm(user=request.user)

    is_teams_enabled = waffle.switch_is_active("Teams")

    return render(request, 'secure/dataset-management.html', {
        "form": form,
        "is_teams_enabled": is_teams_enabled,
    })


@login_required
def directory_management(request, dataset_id):
    if not auth.is_admin(request.user):
        return redirect(reverse("secure:index"))

    dataset = get_object_or_404(Dataset, pk=dataset_id)

    return render(request, "secure/directory-management.html", {
        "dataset": dataset,
    })


@login_required
def instrument_management(request):
    if not auth.is_admin(request.user):
        return redirect(reverse("secure:index"))

    form = InstrumentForm()

    return render(request, 'secure/instrument-management.html', {
        "form": form,
    })


@login_required
def tag_management(request):
    return render(request, 'secure/tag-management.html', {

    })

@login_required
def user_management(request):
    if not auth.is_admin(request.user):
        return redirect(reverse("secure:index"))

    return render(request, 'secure/user-management.html')

@login_required
@waffle_switch('Teams')
def team_management(request):
    if not auth.can_manage_teams(request.user):
        return redirect(reverse("secure:index"))

    return render(request, 'secure/team-management.html', {
        "is_admin": auth.is_admin(request.user),
    })

@login_required
def dt_datasets(request):
    if not auth.can_manage_datasets(request.user):
        return HttpResponseForbidden()

    datasets = Dataset.objects.all()

    if not request.user.is_superuser:
        allowed_team_ids = TeamUser.objects \
            .filter(user=request.user) \
            .filter(role_id__in=[TeamRoles.CAPTAIN.value, TeamRoles.MANAGER.value, ]) \
            .values_list("team_id", flat=True)

        team_datasets_ids = TeamDataset.objects \
            .filter(team_id__in=allowed_team_ids) \
            .values_list("dataset_id", flat=True)

        datasets = datasets.filter(id__in=team_datasets_ids)

    is_teams_enabled = waffle.switch_is_active("Teams")

    if is_teams_enabled:
        datasets = datasets.prefetch_related("teamdataset_set__team")

    data = []
    for dataset in datasets:
        row = {
            "dataset_id": dataset.id,
            "name": dataset.name,
            "title": dataset.title,
            "is_active": dataset.is_active,
            "team": "",
        }

        if is_teams_enabled:
            item = dataset.teamdataset_set.first()
            row["team"] = item.team.name if item else ""

        data.append(row)

    return JsonResponse({"data": data})

@waffle_switch('Teams')
def dt_teams(request):
    if not auth.can_manage_teams(request.user):
        return redirect(reverse("secure:index"))

    teams = Team.objects.all() \
        .annotate(user_count=Count("users", distinct=True)) \
        .annotate(dataset_count=Count("datasets", distinct=True))

    # Limit teams list if not a super user
    if not auth.is_admin(request.user):
        allowed_team_ids = TeamUser.objects \
            .filter(user=request.user) \
            .filter(role_id=TeamRoles.CAPTAIN.value) \
            .values_list("team_id", flat=True)

        teams = teams.filter(id__in=allowed_team_ids)

    return JsonResponse({
        "data": [
            {
                "id": team.id,
                "name": team.name,
                "title": team.title,
                "user_count": team.user_count,
                "dataset_count": team.dataset_count,
            }
            for team in teams
        ]
    })

@login_required
def dt_directories(request, dataset_id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    directories = list(DataDirectory.objects.filter(dataset__id=dataset_id)
                       .values_list("path", "kind", "priority", "whitelist", "blacklist", "id"))

    return JsonResponse({
        "data": directories,
    })


@login_required
def edit_dataset(request, id):
    if not auth.can_manage_datasets(request.user):
        return redirect(reverse("secure:index"))

    status = request.GET.get("status")
    dataset = get_object_or_404(Dataset, pk=id) if int(id) > 0 else Dataset()
    original_dataset_name = dataset.name
    is_new = dataset.pk is None

    # Non-superadmins (essentially team captains) can only manage their own teams' datasets. They can create new
    #   datasets, so this check is only needed for existing datasets
    if not auth.is_admin(request.user) and not is_new:
        team_dataset = TeamDataset.objects.filter(dataset=dataset).first()
        if not team_dataset:
            return redirect(reverse("secure:dataset-management"))

        can_edit_dataset = TeamUser.objects \
            .filter(team=team_dataset.team) \
            .filter(user=request.user) \
            .filter(role_id__in=[TeamRoles.CAPTAIN.value, TeamRoles.MANAGER.value, ]) \
            .exists()
        if not can_edit_dataset:
            return redirect(reverse("secure:dataset-management"))

    if request.POST:
        form = DatasetForm(request.POST, instance=dataset, user=request.user)
        if form.is_valid():
            instance = form.save()

            # Handle reserved dataset names on rename (only for existing datasets)
            if not is_new:
                new_dataset_name = form.cleaned_data.get("name")

                if original_dataset_name != new_dataset_name:
                    # Delete any existing reservation for the new name (allows reclaiming)
                    ReservedDatasetName.objects.filter(name=new_dataset_name).delete()
                    # Reserve the old name
                    ReservedDatasetName.objects.create(name=original_dataset_name, dataset=instance)

            existing = TeamDataset.objects.filter(dataset_id=dataset.id).first()
            team = form.cleaned_data.get("team")

            original_team = existing.team if existing else None
            is_team_removed = False

            # Save the associated team, if any
            if team is None and existing is not None:
                is_team_removed = True
                existing.delete()

            if team is not None and existing is None:
                TeamDataset.objects.create(team=team, dataset=instance)

            if team is not None and existing is not None and existing.team != team:
                is_team_removed = True
                existing.team = team
                existing.save()

            # If a team was removed (or changed to something else) but it was the default dataset for that team,
            #   clear the value
            if is_team_removed and original_team is not None and original_team.default_dataset == instance:
                original_team.default_dataset = None
                original_team.save()

            status = "created" if id == 0 else "updated"

            return redirect(reverse("secure:edit-dataset", kwargs={"id": instance.id}) + "?status=" + status)
    else:
        form = DatasetForm(instance=dataset, user=request.user)

    return render(request, "secure/edit-dataset.html", {
        "status": status,
        "form": form,
        "dataset": dataset,
    })


@login_required
def dataset_bin_count(request, dataset_id):
    if not auth.can_manage_datasets(request.user):
        return HttpResponseForbidden()

    dataset = get_object_or_404(Dataset, pk=dataset_id)

    if not auth.is_admin(request.user) and not TeamDataset.objects.filter(dataset=dataset).exists():
        return HttpResponseForbidden()

    return JsonResponse({
        "bin_count": dataset.bins.count(),
    })


@require_POST
def delete_dataset(request, dataset_id):
    if not auth.can_manage_datasets(request.user):
        return HttpResponseForbidden()

    dataset = get_object_or_404(Dataset, pk=dataset_id)

    if not auth.is_admin(request.user) and not TeamDataset.objects.filter(dataset=dataset).exists():
        return HttpResponseForbidden()

    dataset.delete()

    return JsonResponse({})


@login_required
def edit_directory(request, dataset_id, id):
    if not auth.is_admin(request.user):
        return redirect(reverse("secure:index"))

    if int(id) > 0:
        directory = get_object_or_404(DataDirectory, pk=id)
    else:
        directory = DataDirectory(dataset_id=dataset_id)
        directory.version = DataDirectory.DEFAULT_VERSION

    if request.POST:
        form = DirectoryForm(request.POST, instance=directory, dataset_id=dataset_id)
        if form.is_valid():
            instance = form.save(commit=False)
            if instance.kind == "raw":
                instance.version = None
            instance.save()

            return redirect(reverse("secure:directory-management", kwargs={"dataset_id": dataset_id}))
    else:
        form = DirectoryForm(instance=directory)

    return render(request, "secure/edit-directory.html", {
        "directory": directory,
        "dataset_id": dataset_id,
        "form": form,
    })


@require_POST
def delete_directory(request, dataset_id, id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    directory = get_object_or_404(DataDirectory, pk=id)

    if directory.dataset_id != dataset_id:
        return Http404("No Data Directory matches the given query")

    directory.delete()
    return JsonResponse({})


def dt_instruments(request):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    instruments = list(Instrument.objects.all().values_list("number", "nickname", "id"))

    return JsonResponse({
        "data": instruments
    })


def dt_users(request):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    users = User.objects.filter(is_active=True)

    return JsonResponse({
        "data": [
            {
                "id": user.id,
                "username": user.username,
                "first_name": user.first_name,
                "last_name": user.last_name,
                "email": user.email,
            }
            for user in users
        ]
    })


@login_required
def edit_instrument(request, id):
    if not auth.is_admin(request.user):
        return redirect(reverse("secure:index"))

    if int(id) > 0:
        instrument = get_object_or_404(Instrument, pk=id)
    else:
        instrument = Instrument()

    if request.POST:
        form = InstrumentForm(request.POST, instance=instrument)
        if form.is_valid():
            instance = form.save(commit=False)
            instance.version = Instrument.determine_version(instance.number)

            password = form.cleaned_data["password"]
            if password:
                instance.set_password(password)

            instance.save()

            return redirect(reverse("secure:instrument-management"))
    else:
        form = InstrumentForm(instance=instrument)

    return render(request, "secure/edit-instrument.html", {
        "instrument": instrument,
        "form": form,
    })


def dt_tags(request):
    if not request.user.is_authenticated:
        return HttpResponseForbidden()

    tags = Tag.objects.all() \
        .annotate(bin_count=Count("tagevent__bin", distinct=True)) \
        .values("name", "id", "bin_count")

    return JsonResponse({
        "data": list(tags)
    })


@login_required
def edit_tag(request, id):
    tag = get_object_or_404(Tag, pk=id) if int(id) > 0 else Tag()

    if request.POST:
        form = TagForm(request.POST, instance=tag)
        if form.is_valid():
            instance = form.save(commit=False)
            instance.save()

            return redirect(reverse("secure:tag-management"))
    else:
        form = TagForm(instance=tag)

    return render(request, "secure/edit-tag.html", {
        "tag": tag,
        "form": form,
    })


@login_required
def merge_tag(request, id):
    tag = get_object_or_404(Tag, pk=id) if int(id) > 0 else Tag()

    if request.POST:
        form = MergeTagForm(request.POST, instance=tag)
        if form.is_valid():
            target = form.cleaned_data.get("target")
            dataset = form.cleaned_data.get("dataset")

            # Locate matching tag events
            tag_events = TagEvent.query(tag=tag, dataset=dataset)

            # Get the list of bins already assigned to the target tag to prevent creating duplicates
            assigned_bins = TagEvent.query(tag=target, dataset=dataset).values("bin")

            # Get the bins that will be affected so we can update the modified date
            affected_bin_ids = list(tag_events.values_list("bin_id", flat=True))

            # Update the tag on any records not already assigned to the target tag
            tag_events.exclude(bin__in=assigned_bins).update(tag=target)

            # Remove any records already assigned to the target tag
            tag_events.filter(bin__in=assigned_bins).delete()

            # Update the timestamp on affected bins
            Bin.objects.filter(id__in=affected_bin_ids).update(modified=timezone.now())

            # If the tag is no longer in use on any bins, remove it
            if TagEvent.objects.filter(tag=tag).count() == 0:
                tag.delete()

            return redirect(reverse("secure:tag-management"))
    else:
        form = MergeTagForm(instance=tag)

    return render(request, "secure/merge-tag.html", {
        "tag": tag,
        "form": form,
    })

@login_required
def merge_tag_affected_bins(request, id):
    tag = get_object_or_404(Tag, pk=id)

    dataset_id = request.POST.get("dataset")
    dataset = Dataset.objects.get(pk=dataset_id) if dataset_id else None

    total = TagEvent \
        .query(tag=tag, dataset=dataset) \
        .values("bin_id") \
        .distinct() \
        .count()

    return JsonResponse({
        "total": total,
    })


@require_POST
def delete_tag(request, id):
    if not request.user.is_authenticated:
        return HttpResponseForbidden()

    tag = get_object_or_404(Tag, pk=id)
    tag.delete()

    return JsonResponse({})


@login_required
def edit_user(request, id):
    if not auth.is_admin(request.user):
        return redirect(reverse("secure:index"))

    user = get_object_or_404(User, pk=id) if int(id) > 0 else User()

    if request.POST:
        form = UserForm(request.POST, instance=user)
        if form.is_valid():
            instance = form.save(commit=False)
            instance.username = form.cleaned_data["email"]

            password = form.cleaned_data["password"]
            if password:
                instance.set_password(password)

            instance.save()

            return redirect(reverse("secure:user-management"))
    else:
        form = UserForm(instance=user)

    if int(id) > 0:
        assigned_teams = TeamUser.objects \
            .filter(user=user) \
            .select_related("team", "role")
    else:
        assigned_teams = TeamUser.objects.none()

    return render(request, "secure/edit-user.html", {
        "user_id": user.id,
        "form": form,
        "assigned_teams": assigned_teams,
    })

@login_required
def profile(request):
    if request.POST:
        form = ProfileForm(request.POST, instance=request.user)
        if form.is_valid():
            instance = form.save(commit=False)
            instance.username = form.cleaned_data["email"]

            password = form.cleaned_data["new_password"]
            if password:
                instance.set_password(password)

            instance.save()
            update_session_auth_hash(request, instance)

            messages.success(request, "Your profile has been updated.")

            return redirect(reverse("secure:profile"))
    else:
        form = ProfileForm(instance=request.user)

    is_teams_enabled = waffle.switch_is_active("Teams")

    assigned_teams = []
    if is_teams_enabled:
        assigned_teams = TeamUser.objects \
            .filter(user=request.user) \
            .select_related("team", "role")

    return render(request, "secure/profile.html", {
        "form": form,
        "assigned_teams": assigned_teams,
        "is_teams_enabled": is_teams_enabled,
    })

@login_required
def edit_team(request, id):
    if not auth.can_manage_teams(request.user):
        return redirect(reverse("secure:index"))

    team = get_object_or_404(Team, pk=id) if int(id) > 0 else Team()
    is_new = team.pk is None
    is_admin = auth.is_admin(request.user)

    # Non-superadmins (essentially team captains) can only manage their own teams
    if not is_admin:
        is_team_captain = not is_new and TeamUser.objects \
            .filter(team=team) \
            .filter(user=request.user) \
            .filter(role_id=TeamRoles.CAPTAIN.value) \
            .exists()
        if not is_team_captain:
            return redirect(reverse("secure:team-management"))

    if request.POST:
        form = TeamForm(request.POST, instance=team)
        if form.is_valid():
            original_name = team.name
            original_title = team.title

            instance = form.save(commit=False)

            # These fields are only editable by super admins
            if not is_admin:
                instance.name = original_name
                instance.title = original_title

            instance.save()

            # If this is a new team, and a default dataset is selected, make sure to associate it with
            #  the team. The only allowed values for team should already be datasets not already associated
            #  with any other team
            if is_new and instance.default_dataset is not None:
                # Datasets can only be associated with a single dataset right now, even though it's a many-to-many
                #   relationship that could support more. Because of this, make sure that the dataset selected is
                #   not already associated with another team
                if not TeamDataset.objects.filter(dataset=instance.default_dataset).exists():
                    TeamDataset.objects.create(team=instance, dataset=instance.default_dataset)

            assigned_users_json = form.cleaned_data.get("assigned_users_json")
            assigned_users = json.loads(assigned_users_json)

            # Go through the list of assigned users, updating those that already exist or adding new records for
            #   any additions
            for assigned_user in assigned_users:
                user_id = assigned_user.get("id")
                role_id = assigned_user.get("role_id")

                existing_user = TeamUser.objects.filter(team=instance, user_id=user_id).first()
                if existing_user:
                    existing_user.role_id = role_id
                    existing_user.save()
                    continue

                new_user = TeamUser()
                new_user.team = instance
                new_user.user_id = user_id
                new_user.role_id = role_id
                new_user.save()

            assigned_user_ids = [assigned_user.get("id") for assigned_user in assigned_users]

            # Remove any user relationships that have been unassigned
            TeamUser.objects.filter(team=instance).exclude(user_id__in=assigned_user_ids).delete()

            return redirect(reverse("secure:team-management"))
    else:
        form = TeamForm(instance=team)

    if is_new:
        team_users = TeamUser.objects.none()
    else:
        team_users = TeamUser.objects \
            .filter(team=team) \
            .select_related("user") \
            .order_by("user__last_name", "user__first_name", "user__username")

    all_users = User.objects \
        .filter(is_active=True) \
        .order_by('last_name', 'first_name', 'username')
    assigned_users_json = json.dumps([
        {
            "id": user.user.id,
            "name": user.display_name,
            "role_id": user.role.id,
            "role": user.role.name,
        }
        for user in team_users
    ])

    role_options = TeamRole.objects.all()

    if is_new:
        assigned_team_datasets = TeamDataset.objects.none()
    else:
        assigned_team_datasets = TeamDataset.objects \
            .select_related("dataset") \
            .filter(team=team).order_by("dataset__name") \
            .order_by("dataset__name")
    assigned_datasets_json = json.dumps([
        {
            "name": team_dataset.dataset.name
        }
        for team_dataset in assigned_team_datasets
    ])

    return render(request, "secure/edit-team.html", {
        "team": team,
        "form": form,
        "is_admin": auth.is_admin(request.user),
        "all_users": all_users,
        "assigned_users_json": assigned_users_json,
        "role_options": role_options,
        "assigned_datasets_json": assigned_datasets_json,
    })


@require_POST
def delete_user(request, id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    user = get_object_or_404(User, pk=id)
    user.is_active = False
    user.save()

    return JsonResponse({})

@require_POST
def delete_team(request, id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    team = get_object_or_404(Team, pk=id)
    team.delete()

    return JsonResponse({})



@login_required
def app_settings(request):
    if not auth.is_admin(request.user):
        return redirect(reverse("secure:index"))

    instance = AppSettings.objects.first() or AppSettings()
    confirm = False

    if request.POST:
        form = AppSettingsForm(request.POST, instance=instance)
        if form.is_valid():
            form.save()
            confirm = True
    else:
        form = AppSettingsForm(instance=instance)

    return render(request, "secure/app-settings.html", {
        "form": form,
        "confirm": confirm,
    })


@require_POST
def add_tag(request, bin_id):
    if not auth.can_manage_metadata(request.user):
        return HttpResponseForbidden()

    tag_name = request.POST.get("tag_name", "")
    bin = get_object_or_404(Bin, pid=bin_id)

    if not auth.can_update_bin(request.user, bin):
        return HttpResponseForbidden()

    bin.add_tag(tag_name, user=request.user)

    return JsonResponse({
        "tags": bin.tag_names,
        "bin_modified": bin.modified,
    })


@require_POST
def remove_tag(request, bin_id):
    if not auth.can_manage_metadata(request.user):
        return HttpResponseForbidden()

    tag_name = request.POST.get("tag_name", "")
    bin = get_object_or_404(Bin, pid=bin_id)

    if not auth.can_update_bin(request.user, bin):
        return HttpResponseForbidden()

    bin.delete_tag(tag_name)

    return JsonResponse({
        "tags": bin.tag_names,
        "bin_modified": bin.modified,
    })


@require_POST
def add_comment(request, bin_id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    # TODO: Unlike editing a comment, this was allow for authenticated users, not just staff?

    text = request.POST.get("comment")
    bin = get_object_or_404(Bin, pid=bin_id)
    bin.add_comment(text, request.user)

    return JsonResponse({
        "comments": bin.comment_list,
        "bin_modified": bin.modified,
    })

@require_GET
def edit_comment(request, bin_id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    # TODO: Prior logic used the staff flag to determine if this was editable - do we need a different level than admin?
    # TODO: Editing tags was open to non-staff. Is that still accurate?
    # if not request.user.is_staff:
    #     return HttpResponseForbidden()

    comment_id = request.GET.get("id")
    comment = get_object_or_404(Comment, pk=comment_id)

    return JsonResponse({
        "id": comment.id,
        "content": comment.content,
    })


@require_POST
def update_comment(request, bin_id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    # TODO: Prior logic used the staff flag to determine if this was editable - do we need a different level than admin?
    # if not request.user.is_staff:
    #     return HttpResponseForbidden()

    bin = get_object_or_404(Bin, pid=bin_id)

    comment_id = request.POST.get("id")
    content = request.POST.get("content")
    comment = get_object_or_404(Comment, pk=comment_id)

    comment.content = content
    comment.save()

    # Update the timestamp on the bin
    bin.modified = timezone.now()
    bin.save(update_fields=['modified'])

    return JsonResponse({
        "id": comment.id,
        "comments": bin.comment_list,
        "bin_modified": bin.modified,
    })


@require_POST
def delete_comment(request, bin_id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    # TODO: Prior logic used the staff flag to determine if this was editable - do we need a different level than admin?
    # if not request.user.is_staff:
    #     return HttpResponseForbidden()

    comment_id = request.POST.get("id")
    _ = get_object_or_404(Comment, pk=comment_id)

    bin = get_object_or_404(Bin, pid=bin_id)
    bin.delete_comment(comment_id, request.user)

    return JsonResponse({
        "comments": bin.comment_list,
        "bin_modified": bin.modified,
    })

# dataset syncing
def dataset_sync_lock_key(dataset_id):
    return 'dataset_sync_{}'.format(dataset_id)

def dataset_sync_cancel_key(dataset_id):
    return 'dataset_sync_cancel_{}'.format(dataset_id)

def dataset_sync_task_id_key(dataset_id):
    return 'dataset_sync_task_{}'.format(dataset_id)

def get_dataset_sync_task_id(dataset_id):
    return cache.get(dataset_sync_task_id_key(dataset_id))
    # if there's no task ID the task is just about to start

@require_POST
def sync_dataset(request, dataset_id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    from dashboard.tasks import sync_dataset
    # params
    newest_only = request.POST.get('newest_only') == 'true'
    # ensure that the dataset exists
    ds = get_object_or_404(Dataset, id=dataset_id)
    # attempt to lock the dataset
    lock_key = dataset_sync_lock_key(dataset_id)
    added = cache.add(lock_key, True, timeout=None) # this is atomic
    if not added: # dataset is locked for syncing
        return JsonResponse({ 'state': 'LOCKED' })
    # start the task asynchronously
    cancel_key = dataset_sync_cancel_key(dataset_id)
    r = sync_dataset.delay(dataset_id, lock_key, cancel_key, newest_only=newest_only)
    # cache the task id so we can look it up by dataset id
    cache.set(dataset_sync_task_id_key(dataset_id), r.task_id, timeout=None)
    result = AsyncResult(r.task_id)
    return JsonResponse({ 'state': result.state })

def sync_dataset_status(request, dataset_id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    task_id = get_dataset_sync_task_id(dataset_id)
    if task_id is None:
        # there's no result, which means either
        # - the cache entry for the task id has expired, or
        # - it's the exact moment the task is starting
        # report PENDING
        return JsonResponse({ 'state': 'PENDING' })
    result = AsyncResult(task_id)
    return JsonResponse({
        'state': result.state,
        'info': result.info,
        })

@require_POST
def sync_cancel(request, dataset_id):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    cancel_key = dataset_sync_cancel_key(dataset_id)
    added = cache.add(cancel_key,"cancel")
    if not added:
        return JsonResponse({ 'status': 'already_canceled'})
    else:
        return JsonResponse({ 'status': 'cancelling' })

METADATA_UPLOAD_LOCK_KEY = 'metadata_upload_lock'
METADATA_UPLOAD_CANCEL_KEY = 'metadata_upload_cancel'
METADATA_UPLOAD_TASKID_KEY = 'metadata_upload_task_id'

@login_required
def upload_metadata(request):
    if not auth.can_manage_metadata(request.user):
        return redirect(reverse("secure:index"))

    from dashboard.tasks import import_metadata

    in_progress = ''

    if request.method == "POST":
        confirm = ""
        form = MetadataUploadForm(request.POST, request.FILES)
        if form.is_valid():
            file = request.FILES['file']

            try:
                df = pd.read_csv(file)
                json_df = df.to_json()
            except:
                form.add_error(None, "CSV syntax error")
                return render(request, 'secure/upload-metadata.html', {
                    'form': form,
                    'confirm': '',
                    'in_progress': '',
                    })

            # Filter down the list of bins to update to just ones the user has access to if they are not a super admin.
            if not request.user.is_superuser:
                def get_column(df, possible_names):
                    for possible in possible_names:
                        if possible in df.columns:
                            return possible
                    return None

                # Make sure there's a bin column
                pid_col = get_column(df, BIN_ID_COLUMNS)
                if pid_col is None:
                    form.add_error(None, "need to specify bin ID column")
                    return render(request, 'secure/upload-metadata.html', {
                        'form': form,
                        'confirm': '',
                        'in_progress': '',
                    })

                team_ids = list(TeamUser.objects.filter(user=request.user).values_list('team_id', flat=True))
                pids_to_check = list(df[pid_col])
                bins_ids = Bin.objects \
                    .filter(pid__in=pids_to_check) \
                    .filter(team_id__in=team_ids) \
                    .values_list("pid", flat=True)
                bins_ids = list(bins_ids)

                df = df[df[pid_col].isin(bins_ids)]

                # Blank out any dataset names that are not associated with the user uploading the data to
                #   ensure they cannot assign or unassign bins to datasets they are not privy to
                add_dataset_col = get_column(df, ADD_DATASET_COLUMNS)
                remove_dataset_col = get_column(df, REMOVE_DATASET_COLUMNS)

                if add_dataset_col is not None or remove_dataset_col is not None:
                    valid_dataset_names = auth \
                        .get_associated_datasets(request.user) \
                        .values_list("name", flat=True)

                    if add_dataset_col is not None:
                        df[add_dataset_col] = df[add_dataset_col].apply(
                            lambda x: x if pd.isna(x) or str(x).strip() in valid_dataset_names else ""
                        )

                    if remove_dataset_col is not None:
                        df[remove_dataset_col] = df[remove_dataset_col].apply(
                            lambda x: x if pd.isna(x) or str(x).strip() in valid_dataset_names else ""
                        )

                json_df = df.to_json()

            added = cache.add(METADATA_UPLOAD_LOCK_KEY, True, timeout=None) # this is atomic
            if added:
                r = import_metadata.delay(json_df, METADATA_UPLOAD_LOCK_KEY, METADATA_UPLOAD_CANCEL_KEY)
                cache.set(METADATA_UPLOAD_TASKID_KEY, r.task_id, timeout=None)
                return redirect(reverse("secure:upload-metadata") + "?confirm=true")
            else:
                form.add_error(None, "Upload already in progress, please wait")
                in_progress = 'true'

    else:
        if cache.get(METADATA_UPLOAD_LOCK_KEY) is not None:
            in_progress = 'true'
        confirm = request.GET.get("confirm")
        form = MetadataUploadForm()

    return render(request, 'secure/upload-metadata.html', {
        "form": form,
        "confirm": confirm,
        'in_progress': in_progress,
    })

def metadata_upload_status(request):
    if not auth.can_manage_metadata(request.user):
        return redirect(reverse("secure:index"))

    task_id = cache.get(METADATA_UPLOAD_TASKID_KEY)
    if task_id is None:
        return JsonResponse({ 'state': 'PENDING' })
    result = AsyncResult(task_id)
    info = getattr(result, 'info', '')
    return JsonResponse({
        'state': result.state,
        'info': info,
        })

@require_POST
def metadata_upload_cancel(request):
    if not auth.is_admin(request.user):
        return HttpResponseForbidden()

    added = cache.add(METADATA_UPLOAD_CANCEL_KEY, "cancel")
    if not added:
        return JsonResponse({ 'status': 'already_canceled'})
    else:
        return JsonResponse({ 'status': 'cancelling' })

@require_POST
def toggle_skip(request):
    if not auth.can_manage_metadata(request.user):
        return HttpResponseForbidden()

    bin_id = request.POST.get("bin_id")
    skipped = request.POST.get("skipped") == "true"

    bin = get_object_or_404(Bin, pid=bin_id)
    if not auth.can_update_bin(request.user, bin):
        return HttpResponseForbidden()

    bin.skip = not skipped
    bin.modified = timezone.now()
    bin.save()

    return JsonResponse({
        "bin_id": bin_id,
        "skipped": not skipped,
        "modified": bin.modified,
    })

@login_required
def bin_management(request):
    if not auth.can_manage_bins(request.user):
        return redirect(reverse("secure:index"))

    form = BinSearchForm(user=request.user)

    # This is not ideal, but loading the action form initially means we can use the assigned/unassigned datasets
    #  elements and pre-render them before a search is run
    action_form = BinActionForm(user=request.user)

    # Additional criteria on page load is only needed when the teams feature is not enabled. When it is, the data will
    #  be populated after the user selects a team in the UI
    criteria = {}
    if not waffle.switch_is_active("Teams"):
        bins = Bin.objects.all()

        criteria["datasets"] =  BinSearchForm.build_dataset_choices(bins)
        criteria["instruments"] = BinSearchForm.build_instrument_choices(bins)
        criteria["cruises"] = BinSearchForm.build_cruise_choices(bins)
        criteria["sample_types"] = BinSearchForm.build_sample_type_choices(bins)
        criteria["tags"] = BinSearchForm.build_tag_choices(bins)

    return render(request, 'secure/bin-management.html', {
        "form": form,
        "action_form": action_form,
        **criteria,
    })

@login_required
@require_POST
def bin_management_criteria(request):
    if not auth.can_manage_bins(request.user):
        return redirect(reverse("secure:index"))

    team_id = request.POST.get("team")

    if not auth.is_admin(request.user):
        # Only super-admins can search for bins w/o a team
        if team_id == BinManagementTeamFilters.UNASSIGNED.value:
            return HttpResponseForbidden()

        # Ensure this user has access to the team
        matching_teams = auth.get_associated_teams(request.user).filter(id=team_id)
        if not matching_teams.exists():
            return HttpResponseForbidden()

    if team_id == BinManagementTeamFilters.UNASSIGNED.value:
        bins = Bin.objects.filter(team__isnull=True)
    else:
        bins = Bin.objects.filter(team_id=team_id)

    datasets =  BinSearchForm.build_dataset_choices(bins)
    instruments = BinSearchForm.build_instrument_choices(bins)
    cruises = BinSearchForm.build_cruise_choices(bins)
    sample_types = BinSearchForm.build_sample_type_choices(bins)
    tags = BinSearchForm.build_tag_choices(bins)

    return JsonResponse({
        "datasets": datasets,
        "instruments": instruments,
        "cruises": cruises,
        "sample_types": sample_types,
        "tags": tags,
    })

@login_required
@require_POST
def bin_management_search(request):
    if not auth.can_manage_bins(request.user):
        return redirect(reverse("secure:index"))

    form = BinSearchForm(request.POST, user=request.user)
    if not form.is_valid():
        return JsonResponse({
            "success": False,
            "errors": form.errors,
        })

    bin_qs = build_bin_query_from_form_data(request.user, form)
    total = bin_qs.count()

    return JsonResponse({
        "success": True,
        "total": total,
    })

@login_required
def bin_management_export(request, dataset_name=None):
    if not auth.can_manage_bins(request.user):
        return redirect(reverse("secure:index"))

    # This is somewhat redundant because you can't export unless you've already searched (and thus, validated the
    #   for inputs). But it's necessary to make sure the cleaned_data array of the form is populated
    form = BinSearchForm(request.POST, user=request.user)
    if not form.is_valid():
        return JsonResponse({
            "success": False,
            "errors": form.errors,
        })

    bin_qs = build_bin_query_from_form_data(request.user, form)
    df = export_metadata(None, bin_qs, form.cleaned_data.get("include_actions"))
    filename = 'bins.csv'

    csv_buf = BytesIO()
    df.to_csv(csv_buf, mode='wb', quoting=csv.QUOTE_NONNUMERIC, index=None)
    csv_buf.seek(0)

    response = StreamingHttpResponse(csv_buf, content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename={filename}'

    return response

@login_required
@require_POST
def bin_management_execute(request):
    if not auth.can_manage_bins(request.user):
        return redirect(reverse("secure:index"))

    # This is somewhat redundant because you can't export unless you've already searched (and thus, validated the
    #   for inputs). But it's necessary to make sure the cleaned_data array of the form is populated
    form = BinSearchForm(request.POST, user=request.user)
    if not form.is_valid():
        return JsonResponse({
            "success": False,
            "errors": form.errors,
        })

    action_form = BinActionForm(request.POST, user=request.user)
    if not action_form.is_valid():
        return JsonResponse({
            "success": False,
            "errors": action_form.errors,
        })

    bin_qs = build_bin_query_from_form_data(request.user, form)

    action = action_form.cleaned_data.get("action")

    if action == BinManagementActions.SKIP_BINS.value:
        return update_skip(bin_qs, True)

    if action == BinManagementActions.UNSKIP_BINS.value:
        return update_skip(bin_qs, False)

    if action == BinManagementActions.ASSIGN_DATASET.value:
        return assign_dataset(bin_qs, action_form.cleaned_data.get("assigned_dataset"))

    if action == BinManagementActions.UNASSIGN_DATASET.value:
        return unassign_dataset(bin_qs, action_form.cleaned_data.get("unassigned_dataset"))

    return JsonResponse({
        "success": False,
        "message": f"Please choose an action to perform",
    })

def build_bin_query_from_form_data(user, form):
    dataset = form.cleaned_data.get("dataset")
    team_value = form.cleaned_data.get("team")
    start_date = form.cleaned_data.get("start_date")
    end_date = form.cleaned_data.get("end_date")
    instrument = form.cleaned_data.get("instrument")
    cruise = form.cleaned_data.get("cruise")
    sample_type = form.cleaned_data.get("sample_type")
    tag = form.cleaned_data.get("tag")
    tags = [tag] if tag else []

    # Pull the selected team from the form data. Only one selection is possible in the UI right now, even though the bin
    #   query supports a list
    team_names = request_get_team_name(team_value)

    return bin_management_query(
        user,
        start=start_date,
        end=end_date,
        dataset_name=dataset,
        instrument_number=request_get_instrument(instrument),
        tags=tags,
        cruise=cruise,
        sample_type=sample_type,
        team_names=team_names)

def update_skip(bin_qs, is_skipped):
    total = 0

    for bin in bin_qs:
        bin.skip = is_skipped
        bin.modified = timezone.now()
        bin.save()

        total += 1

    return JsonResponse({
        "success": True,
        "message": f"{total} bin(s) have been updated successfully",
    })

def assign_dataset(bin_qs, dataset):
    # This logic requires bin_qs to be a queryset, so at least one search option must have been specified
    num_already_assigned = dataset.bins.filter(id__in=bin_qs.values_list("id", flat=True)).count()

    dataset.bins.add(*bin_qs)

    # Update the timestamp on all updated bins
    bin_qs.update(modified=timezone.now())

    total = bin_qs.count()
    num_assigned = total - num_already_assigned
    label_assigned = "bins" if num_assigned != 1 else "bin"
    label_already_assigned = "bins" if num_already_assigned != 1 else "bin"
    msg = f"{num_assigned} {label_assigned} assigned to dataset {dataset}"

    if num_already_assigned == 0:
        return JsonResponse({
            "success": True,
            "message": msg,
        })

    return JsonResponse({
        "success": True,
        "message": msg + f" ({num_already_assigned} {label_already_assigned} already assigned)",
    })

def unassign_dataset(bin_qs, dataset):
    # This logic requires bin_qs to be a queryset, so at least one search option must have been specified
    num_assigned = dataset.bins.filter(id__in=bin_qs.values_list("id", flat=True)).count()

    if num_assigned == 0:
        return JsonResponse({
            "success": True,
            "message": f"No bins were unassigned because there weren't any assigned to dataset {dataset}",
        })

    dataset.bins.remove(*bin_qs)

    # Update the timestamp on all updated bins
    bin_qs.update(modified=timezone.now())

    label = "bins" if num_assigned != 1 else "bin"
    return JsonResponse({
        "success": True,
        "message": f"{num_assigned} {label} unassigned from dataset {dataset}",
    })


# TODO: This is duplicated in dashboard/views - make a common helper method
def request_get_instrument(instrument_string):
    i = instrument_string
    if i is not None and i:
        if i.lower().startswith('ifcb'):
            i = i[4:]
        return int(i)


def request_get_team_name(team_value: str):
    if not team_value:
        return None

    if team_value == BinManagementTeamFilters.UNASSIGNED.value:
        return [team_value]

    team = Team.objects.filter(pk=int(team_value)).first()

    return [team.name] if team else None


@login_required
@waffle_switch('DashboardApi')
def api_key_management(request):
    "Self-service management of the logged-in user's API keys."
    form = ApiKeyForm(user=request.user)
    new_raw_key = request.session.pop('new_api_key', None)

    return render(request, 'secure/api-key-management.html', {
        "form": form,
        "keys": ApiKey.objects.filter(user=request.user),
        "new_raw_key": new_raw_key,
        "can_sync": auth.is_admin(request.user),
    })


def _expiry_from_form(cleaned_data, start=None):
    "expires_at computed from the given start date (defaults to now), or None for no expiry."
    if cleaned_data.get("expiry") == "days" and cleaned_data.get("days"):
        return (start or timezone.now()) + timedelta(days=cleaned_data["days"])
    return None


@login_required
@waffle_switch('DashboardApi')
@require_POST
def create_api_key(request):
    form = ApiKeyForm(request.POST, user=request.user)

    if not form.is_valid():
        return render(request, 'secure/api-key-management.html', {
            "form": form,
            "keys": ApiKey.objects.filter(user=request.user),
            "can_sync": auth.is_admin(request.user),
        })

    raw_key, api_key = ApiKey.objects.create_key(
        user=request.user,
        name=form.cleaned_data["name"],
        scopes=form.cleaned_data["scopes"],
        description=form.cleaned_data.get("description", ""),
        expires_at=_expiry_from_form(form.cleaned_data),
    )
    # show the raw key once, on the next page load only (so it isn't lost to a refresh)
    request.session['new_api_key'] = raw_key
    return redirect(reverse('secure:api-key-management'))


@login_required
@waffle_switch('DashboardApi')
def edit_api_key(request, key_id):
    "Edit a key's scopes, description and expiry; the key value itself is immutable."
    api_key = get_object_or_404(ApiKey, id=key_id)
    if api_key.user_id != request.user.id and not auth.is_admin(request.user):
        return HttpResponseForbidden()

    # expired keys are dead: they cannot be edited or revived, only replaced
    #   (create a new key and delete this one)
    if api_key.revoked or api_key.is_expired:
        return redirect(reverse('secure:api-key-management'))

    if request.method == "POST":
        form = EditApiKeyForm(request.POST, user=api_key.user, created_at=api_key.created_at)

        if form.is_valid():
            api_key.scopes = form.cleaned_data["scopes"]
            api_key.description = form.cleaned_data.get("description", "")
            # expiry is computed against the original creation date, not now
            api_key.expires_at = _expiry_from_form(
                form.cleaned_data, start=api_key.created_at
            )
            api_key.save(update_fields=["scopes", "description", "expires_at"])

            return redirect(reverse('secure:api-key-management'))
    else:
        days = (api_key.expires_at - api_key.created_at).days if api_key.expires_at else None
        form = EditApiKeyForm(
            user=api_key.user, created_at=api_key.created_at,
            initial={
                "description": api_key.description,
                "scopes": api_key.scopes,
                "expiry": "days" if api_key.expires_at else "never",
                "days": days,
            },
        )

    return render(request, 'secure/edit-api-key.html', {
        "api_key": api_key,
        "form": form,
    })


@login_required
@waffle_switch('DashboardApi')
@require_POST
def revoke_api_key(request, key_id):
    api_key = get_object_or_404(ApiKey, id=key_id)
    if api_key.user_id != request.user.id and not auth.is_admin(request.user):
        return HttpResponseForbidden()

    api_key.revoked = True
    api_key.save(update_fields=["revoked"])

    return redirect(reverse('secure:api-key-management'))


@login_required
@waffle_switch('DashboardApi')
@require_POST
def delete_api_key(request, key_id):
    api_key = get_object_or_404(ApiKey, id=key_id)
    if api_key.user_id != request.user.id and not auth.is_admin(request.user):
        return HttpResponseForbidden()

    # only dead keys (revoked or expired) may be deleted
    if not api_key.revoked and not api_key.is_expired:
        return redirect(reverse('secure:api-key-management'))

    api_key.delete()

    return redirect(reverse('secure:api-key-management'))
