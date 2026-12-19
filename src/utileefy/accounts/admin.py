"""The admin site: everything about a person on one page, and every task finished where it starts.

People is the main page. A person's page holds their details, tools (a
checklist of titles), limits (inline rows), usage, recent activity, invitation
and whether a key is stored, with Suspend / Activate / Delete / Renew / Revoke
buttons on top. Inviting is one form. Presets, Invitations, Audit log and Usage
are the lists across everyone; each row links to the person's page, so no task
needs an id, email or key copied from one screen to another.
"""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlencode

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.actions import delete_selected
from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Max, Q, Sum
from django.http import HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from utileefy.accounts import access, audit, invites, people
from utileefy.accounts.limits import COUNTED
from utileefy.accounts.models import (
    AuditEntry, Invitation, Key, Limit, Person, Preset, PresetLimit, RunRecord,
)
from utileefy.tools import BY_SLUG, TOOLS, title

admin.site.site_header = "utileefy admin"
admin.site.site_title = "utileefy admin"
admin.site.index_title = "People, presets and usage"
admin.site.site_url = "/"
# Only the admin: a superuser, still active. is_staff alone (Django's default) is not enough.
admin.site.has_permission = lambda request: bool(request.user.is_active and request.user.is_superuser)

# People are managed only through People: Django's own user and group pages would be a second,
# inconsistent way in (a user without a person, a password to set).
for _model in (User, Group):
    if admin.site.is_registered(_model):
        admin.site.unregister(_model)

TOOL_CHOICES = [(t.slug, t.title) for t in TOOLS]
# Only on-box tools are limited; a tool on the person's own key never counts.
LIMIT_TOOL_CHOICES = [("", "---------")] + [(t.slug, t.title) for t in TOOLS if t.on_box]
ADMIN_EMAIL_HERE = "The admin's email comes from UTILEEFY_ADMIN_EMAIL; change it there."


def person_url(person_or_id) -> str:
    pk = getattr(person_or_id, "pk", person_or_id)
    return reverse("admin:accounts_person_change", args=[pk])


def audit_url(email: str) -> str:
    return f"{reverse('admin:accounts_auditentry_changelist')}?{urlencode({'actor_email': email})}"


def megabytes(n) -> str:
    return "" if n is None else f"{n / 1048576:,.1f} MB"


def number(v, digits=1) -> str:
    return "" if v is None else f"{v:,.{digits}f}"


def when(dt) -> str:
    return timezone.localtime(dt).strftime("%a %d %b %Y %H:%M") if dt else ""


def _by(request) -> str:
    """The admin's email for the audit log ("" in laptop mode, whose admin has none)."""
    return (getattr(request.user, "email", "") or "").lower()


# ---- form pieces shared by people, presets and the invite form ----

class ToolsField(forms.MultipleChoiceField):
    """The tool shelf as a checklist of titles; stores slugs, in shelf order."""

    widget = forms.CheckboxSelectMultiple

    def __init__(self, **kwargs):
        kwargs.setdefault("required", False)
        kwargs.setdefault("choices", TOOL_CHOICES)
        super().__init__(**kwargs)

    def clean(self, value):
        return invites.clean_tools(super().clean(value))


class LimitToolField(forms.ChoiceField):
    def __init__(self, **kwargs):
        kwargs.setdefault("choices", LIMIT_TOOL_CHOICES)
        kwargs.setdefault("label", "Tool")
        super().__init__(**kwargs)


class LimitRowForm(forms.ModelForm):
    """One limit row: the tool chosen by title, runs per 3 hours and per week (blank = no limit)."""

    tool = LimitToolField()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        current = getattr(self.instance, "tool", "")
        if current and current not in dict(LIMIT_TOOL_CHOICES):
            # A limit on a tool no longer on the shelf (or not on the box) still shows, by its name.
            self.fields["tool"].choices = LIMIT_TOOL_CHOICES + [(current, title(current))]
        for name in ("per_3h", "per_week"):
            if name in self.fields:
                self.fields[name].widget.attrs["placeholder"] = "no limit"


class LimitInline(admin.TabularInline):
    model = Limit
    form = LimitRowForm
    fields = ("tool", "per_3h", "per_week")
    extra = 1
    verbose_name = "limit"
    verbose_name_plural = "Limits"


class PresetLimitInline(LimitInline):
    model = PresetLimit


# ---- people ----

class PersonForm(forms.ModelForm):
    email = forms.EmailField(required=False)  # needed, except by laptop mode's local admin, who has none
    first_name = forms.CharField(required=False, max_length=150)
    last_name = forms.CharField(required=False, max_length=150)
    tools = ToolsField()

    class Meta:
        model = Person
        fields = ("tools", "space_gb")
        labels = {"space_gb": "Space (GB)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        user = getattr(self.instance, "user", None) if self.instance.pk else None
        if user is not None:
            self.initial.update(email=user.email, first_name=user.first_name, last_name=user.last_name)

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if not email:
            if self.instance.pk and not self.instance.email:
                return ""  # the local admin stays without one
            raise forms.ValidationError("An email is needed: it is how they sign in.")
        if self.instance.pk and email != self.instance.email:
            if self.instance.user.is_superuser:
                raise forms.ValidationError(ADMIN_EMAIL_HERE)
            if settings.ADMIN_EMAIL and email == settings.ADMIN_EMAIL:
                raise forms.ValidationError(invites.ADMIN_EMAIL_TAKEN)
            if people.busy(self.instance):
                raise forms.ValidationError(
                    f"{self.instance.email} has a run running; change the email once it finishes.")
        others = User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email))
        if self.instance.pk:
            others = others.exclude(pk=self.instance.user_id)
        other = others.first()
        if other is not None:
            person = Person.objects.filter(user=other).first()
            if person is not None:
                raise forms.ValidationError(format_html(
                    '<a href="{}">{}</a> already has a person page.', person_url(person), email))
            raise forms.ValidationError(f"{email} is already a user name here.")
        return email


@admin.register(Person)
class PersonAdmin(admin.ModelAdmin):
    form = PersonForm
    inlines = [LimitInline]
    list_display = ("email", "first_name", "last_name", "status", "created", "last_sign_in")
    list_display_links = ("email",)
    list_filter = ("status", "preset")
    search_fields = ("user__email", "user__first_name", "user__last_name")
    list_select_related = ("user",)
    ordering = ("user__email",)
    actions = ["suspend_people", "activate_people"]
    readonly_fields = ("status", "preset", "created", "last_sign_in",
                       "usage", "recent_activity", "invitation", "keys")
    fieldsets = [
        (None, {"fields": ("email", "first_name", "last_name", "status", "preset", "created",
                           "last_sign_in", "space_gb")}),
        ("Tools", {"fields": ("tools",)}),
        ("Usage", {"fields": ("usage",)}),
        ("Recent activity", {"fields": ("recent_activity",)}),
        ("Invitation", {"fields": ("invitation",)}),
        ("Keys", {"fields": ("keys",)}),
    ]

    # -- list columns --

    @admin.display(ordering="user__email", description="email")
    def email(self, obj):
        return obj.email or "(local admin)"

    @admin.display(ordering="user__first_name", description="first name")
    def first_name(self, obj):
        return obj.user.first_name

    @admin.display(ordering="user__last_name", description="last name")
    def last_name(self, obj):
        return obj.user.last_name

    # -- the read-only sections of a person's page --

    @admin.display(description="This week, and the last 3 hours")
    def usage(self, obj):
        now = timezone.now()
        rows = (RunRecord.objects.filter(person=obj, started__gte=now - timedelta(days=7))
                .values("tool")
                .annotate(h3=Count("id", filter=Q(started__gte=now - timedelta(hours=3), state__in=COUNTED)),
                          week=Count("id", filter=Q(state__in=COUNTED)),
                          refused=Count("id", filter=Q(state="refused")),
                          cpu=Sum("cpu_s"), peak=Max("peak_mb"), disk=Sum("disk_bytes"))
                .order_by("tool"))
        if not rows:
            return "No runs this week."
        body = format_html_join("", "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>",
                                ((title(r["tool"]), r["h3"], r["week"], r["refused"], number(r["cpu"]),
                                  number(r["peak"]), megabytes(r["disk"])) for r in rows))
        return format_html(
            "<table><thead><tr><th>Tool</th><th>Runs, last 3 hours</th><th>Runs, this week</th>"
            "<th>Refused, this week</th><th>CPU seconds</th><th>Peak MB</th><th>Disk</th></tr></thead>"
            "<tbody>{}</tbody></table>", body)

    @admin.display(description="Last 20 entries")
    def recent_activity(self, obj):
        email = obj.email
        if not email:
            return "No email, so nothing is recorded under one."
        mine = Q(actor_email=email) | Q(target=email)
        for old, until in people.previous_emails(obj).items():
            # Only while it was theirs: the address may since have gone to someone else.
            mine |= (Q(actor_email=old) | Q(target=old)) & Q(time__lte=until)
        entries = AuditEntry.objects.filter(mine)[:20]
        if not entries:
            return "Nothing yet."
        link = audit_url(email)
        lines = format_html_join("", '<li><a href="{}">{} &middot; {}{}{}</a></li>', (
            (link, when(e.time), e.action, _target_shown(e, email), f" ({e.detail})" if e.detail else "")
            for e in entries))
        return format_html('<ul class="audit-lines">{}</ul><p><a href="{}">The full log for {}</a></p>',
                           lines, link, email)

    @admin.display(description="Invitation")
    def invitation(self, obj):
        inv = invites.latest(obj)
        if inv is None:
            return "No invitation."
        accepted = f", accepted {when(inv.accepted)}" if inv.accepted else ""
        return format_html("<strong>{}</strong>: sent {}, expires {}{}", inv.state, when(inv.sent),
                           when(inv.expires), accepted)

    @admin.display(description="Stored keys")
    def keys(self, obj):
        # Names only: never a value, nor its last four characters.
        names = set(Key.objects.filter(person=obj).values_list("name", flat=True))
        lines = ["OpenAI key: set" if "openai" in names else "OpenAI key: not set"]
        lines += [f"{name} key: set" for name in sorted(names - {"openai"})]
        return format_html_join("", "<div>{}</div>", ((line,) for line in lines))

    # -- pages --

    def get_urls(self):
        view = self.admin_site.admin_view
        return [
            path("invite/", view(self.invite_view), name="accounts_person_invite"),
            path("<path:object_id>/suspend/", view(self.button(self._suspend)), name="accounts_person_suspend"),
            path("<path:object_id>/activate/", view(self.button(self._activate)), name="accounts_person_activate"),
            path("<path:object_id>/renew/", view(self.button(self._renew)), name="accounts_person_renew"),
            path("<path:object_id>/revoke/", view(self.button(self._revoke)), name="accounts_person_revoke"),
        ] + super().get_urls()

    def add_view(self, request, form_url="", extra_context=None):
        return HttpResponseRedirect(reverse("admin:accounts_person_invite"))

    def change_view(self, request, object_id, form_url="", extra_context=None):
        person = self.get_object(request, object_id)
        context = dict(extra_context or {})
        if person is not None:
            inv = invites.latest(person)
            context.update(
                can_suspend=person.status != "suspended",
                can_activate=person.status != "active",
                can_renew=inv is not None and inv.accepted is None,
                can_revoke=inv is not None and inv.state == "open",
            )
        return super().change_view(request, object_id, form_url, extra_context=context)

    def button(self, act):
        """A POST-only button on a person's page; it does its thing, then goes back to that page."""
        def view(request, object_id):
            if request.method != "POST":
                return HttpResponseNotAllowed(["POST"])
            if not self.has_change_permission(request):
                raise PermissionDenied
            person = get_object_or_404(Person.objects.select_related("user"), pk=object_id)
            act(request, person)
            return HttpResponseRedirect(person_url(person))
        return view

    def _suspend(self, request, person):
        why = people.refusal(access.current_person(request), [person], "suspend")
        if why:
            self.message_user(request, why, messages.ERROR)
        elif people.suspend(person, request):
            self.message_user(request, f"Suspended {person.email} and signed them out.", messages.SUCCESS)
        else:
            self.message_user(request, f"Nothing to do: {person.email} was already suspended.", messages.INFO)

    def _activate(self, request, person):
        if people.activate(person, request):
            self.message_user(request, f"Activated {person.email}.", messages.SUCCESS)
        else:
            self.message_user(request, f"Nothing to do: {person.email} was already active.", messages.INFO)

    def _renew(self, request, person):
        inv = invites.latest(person)
        if inv is None or inv.accepted is not None:
            self.message_user(request, f"There is no invitation to renew for {person.email}.", messages.ERROR)
            return
        say_mail(self, request, person.email, invites.renew(inv, request=request, site=_site(request)),
                 "Renewed for 7 days the invitation of {email}")

    def _revoke(self, request, person):
        inv = invites.latest(person)
        if inv is None or inv.state != "open":
            self.message_user(request, f"There is no open invitation for {person.email}.", messages.ERROR)
            return
        invites.revoke(inv, request=request)
        self.message_user(request, f"Revoked the invitation for {person.email}.", messages.SUCCESS)

    def invite_view(self, request):
        if not self.has_change_permission(request):
            raise PermissionDenied
        form = InviteForm(request.POST or None)
        limits = InviteLimitFormSet(request.POST or None, prefix="limits")
        if request.method == "POST" and form.is_valid() and limits.is_valid():
            person = self._invite(request, form, limits)
            if person is not None:
                say_mail(self, request, person.email, person.mail, "Invited {email}")
                return HttpResponseRedirect(person_url(person))
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Invite someone",
            "form": form,
            "limits": limits,
            "presets": _preset_summaries(),
            "mail_configured": invites.mail_configured(),
        }
        return TemplateResponse(request, "admin/accounts/person/invite.html", context)

    def _invite(self, request, form, limits) -> Person | None:
        """The new person, or None with the reason put on the form."""
        data = form.cleaned_data
        rows = [(r["tool"], r.get("per_3h"), r.get("per_week")) for r in limits.cleaned_data
                if r and r.get("tool")]
        if data["preset"] and rows:
            form.add_error("preset", "Pick a preset or limits, not both. (After inviting, their page "
                                     "lets you change a limit.)")
            return None
        try:
            return invites.invite(data["email"], data["first_name"], data["last_name"], data["preset"],
                                  data["tools"], rows, data["space_gb"], by=_by(request),
                                  request=request, site=_site(request))
        except invites.AlreadyInvited as err:
            form.add_error("email", format_html('<a href="{}">{}</a> already has a person page.',
                                                person_url(err.person), err.person.email))
        except ValueError as err:
            form.add_error("email", str(err))
        return None

    # -- deleting: refused for yourself and the last admin; files go, records stay --

    def delete_view(self, request, object_id, extra_context=None):
        person = self.get_object(request, object_id)
        if person is not None:
            why = people.refusal(access.current_person(request), [person], "delete")
            if why:
                self.message_user(request, why, messages.ERROR)
                return HttpResponseRedirect(person_url(person))
        return super().delete_view(request, object_id, extra_context)

    def get_deleted_objects(self, objs, request):
        # A person's invitations, limits and keys are theirs and go with them, even though the
        # Invitations list itself never deletes one.
        deleted, counts, _perms_needed, protected = super().get_deleted_objects(objs, request)
        return deleted, counts, set(), protected

    def delete_model(self, request, obj):
        people.delete(obj, request)

    def delete_queryset(self, request, queryset):
        for person in list(queryset.select_related("user")):
            people.delete(person, request)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if "delete_selected" in actions:
            # Same name, so Django's confirmation page posts back to it; the guard runs first.
            actions["delete_selected"] = (PersonAdmin.delete_people, "delete_selected", "Delete selected people")
        return actions

    @staticmethod
    def delete_people(modeladmin, request, queryset):
        why = people.refusal(access.current_person(request), list(queryset), "delete")
        if why:
            modeladmin.message_user(request, why, messages.ERROR)
            return None
        return delete_selected(modeladmin, request, queryset)

    @admin.action(description="Suspend selected people")
    def suspend_people(self, request, queryset):
        targets = list(queryset.select_related("user"))
        why = people.refusal(access.current_person(request), targets, "suspend")
        if why:
            self.message_user(request, why, messages.ERROR)
            return
        n = sum(people.suspend(p, request) for p in targets)
        self.message_user(request, f"Suspended {n} {'person' if n == 1 else 'people'}.", messages.SUCCESS)

    @admin.action(description="Activate selected people")
    def activate_people(self, request, queryset):
        n = sum(people.activate(p, request) for p in queryset.select_related("user"))
        self.message_user(request, f"Activated {n} {'person' if n == 1 else 'people'}.", messages.SUCCESS)

    # -- saving: names and email on the user, tools and limits audited --

    def save_model(self, request, obj, form, change):
        before = (list(Person.objects.filter(pk=obj.pk).values_list("tools", flat=True).first() or [])
                  if change else None)
        super().save_model(request, obj, form, change)
        user = obj.user
        names = {"first_name": form.cleaned_data.get("first_name", ""),
                 "last_name": form.cleaned_data.get("last_name", "")}
        changed = [k for k, v in names.items() if getattr(user, k) != v]
        for k in changed:
            setattr(user, k, names[k])
        if changed:
            user.save(update_fields=changed)
        people.change_email(obj, form.cleaned_data.get("email", ""), request)
        # Audited once saved, under the email they now have.
        if before is not None and before != list(obj.tools or []):
            audit.record(request, audit.TOOLS_CHANGED, target=obj.email,
                         detail=people.tools_detail(before, obj.tools or []))

    def save_related(self, request, form, formsets, change):
        before = people.limits_of(form.instance.limits.all()) if change else {}
        super().save_related(request, form, formsets, change)
        after = people.limits_of(form.instance.limits.all())
        if before != after:
            audit.record(request, audit.LIMITS_CHANGED, target=form.instance.email,
                         detail=people.limits_detail(before, after))


def _target_shown(entry: AuditEntry, email: str) -> str:
    target = entry.target
    if not target or target == email:
        return ""
    if entry.action in (audit.RUN_STARTED, audit.RUN_REFUSED) and target in BY_SLUG:
        return f" {title(target)}"
    return f" {target}"


def _site(request) -> str:
    return invites.site_url(request.build_absolute_uri("/"))


def say_mail(modeladmin, request, email: str, result: invites.Mail, done: str) -> None:
    """Tell the admin what happened to the email; when it was not sent, give the exact text to send."""
    if result.emailed:
        modeladmin.message_user(request, f"{done.format(email=email)}, and emailed the invitation.", messages.SUCCESS)
        return
    why = result.error or "email isn't set up here, so nothing was sent"
    modeladmin.message_user(request, format_html(
        '{}, but {}. Send this to {}:<pre class="invite-text">{}</pre>', done.format(email=email), why, email,
        result.text),
        messages.WARNING)


# ---- the invite form ----

class InviteForm(forms.Form):
    email = forms.EmailField(help_text="Their Google account's address.")
    first_name = forms.CharField(required=False, max_length=150)
    last_name = forms.CharField(required=False, max_length=150)
    preset = forms.ModelChoiceField(Preset.objects.order_by("name"), required=False,
                                    empty_label="(none: pick tools and limits below)",
                                    help_text="Copies the preset's tools, limits and space.")
    tools = ToolsField(help_text="Only without a preset.")
    space_gb = forms.IntegerField(required=False, min_value=0, label="Space (GB)",
                                  help_text="Blank: the preset's, or 5 without one.")

    def clean(self):
        data = super().clean()
        if data.get("preset") and data.get("tools"):
            raise forms.ValidationError(
                "Pick a preset or tools, not both. (After inviting, their page lets you add a tool.)")
        return data


class InviteLimitRow(forms.Form):
    tool = LimitToolField(required=False)
    per_3h = forms.IntegerField(required=False, min_value=0, label="Per 3 hours")
    per_week = forms.IntegerField(required=False, min_value=0, label="Per week")


InviteLimitFormSet = forms.formset_factory(InviteLimitRow, extra=3)


def _preset_summaries() -> list[dict]:
    return [{
        "name": p.name,
        "url": reverse("admin:accounts_preset_change", args=[p.pk]),
        "tools": ", ".join(title(s) for s in p.tools or []) or "none yet",
        "limits": people.limits_detail({}, people.limits_of(p.limits.all())).split(" → ")[1],
        "space_gb": p.space_gb,
    } for p in Preset.objects.order_by("name").prefetch_related("limits")]


# ---- presets ----

class PresetForm(forms.ModelForm):
    tools = ToolsField()

    class Meta:
        model = Preset
        fields = ("name", "tools", "space_gb")
        labels = {"space_gb": "Space (GB)"}


@admin.register(Preset)
class PresetAdmin(admin.ModelAdmin):
    form = PresetForm
    inlines = [PresetLimitInline]
    list_display = ("name", "tool_titles", "space", "people_on_it")
    actions = ["apply_to_everyone"]

    @admin.display(description="tools")
    def tool_titles(self, obj):
        return ", ".join(title(s) for s in obj.tools or []) or "none yet"

    @admin.display(ordering="space_gb", description="space")
    def space(self, obj):
        return f"{obj.space_gb} GB"

    @admin.display(description="people on it")
    def people_on_it(self, obj):
        n = obj.people.count()
        url = f"{reverse('admin:accounts_person_changelist')}?{urlencode({'preset__id__exact': obj.pk})}"
        return format_html('<a href="{}">{}</a>', url, n)

    def get_urls(self):
        return [path("<path:object_id>/apply/", self.admin_site.admin_view(self.apply_view),
                     name="accounts_preset_apply")] + super().get_urls()

    @admin.action(description="Apply to everyone on this preset")
    def apply_to_everyone(self, request, queryset):
        presets = list(queryset)
        if len(presets) != 1:
            self.message_user(request, "Pick one preset to apply.", messages.ERROR)
            return None
        return HttpResponseRedirect(reverse("admin:accounts_preset_apply", args=[presets[0].pk]))

    def apply_view(self, request, object_id):
        if not self.has_change_permission(request):
            raise PermissionDenied
        preset = get_object_or_404(Preset, pk=object_id)
        on_it = list(Person.objects.filter(preset=preset).select_related("user").order_by("user__email"))
        if request.method == "POST" and request.POST.get("post") == "yes":
            with transaction.atomic():
                n = sum(people.apply_preset(p, request) for p in on_it)
            self.message_user(request, f"{preset.name} applied: {n} of {len(on_it)} "
                                       f"{'person' if len(on_it) == 1 else 'people'} changed.", messages.SUCCESS)
            return HttpResponseRedirect(reverse("admin:accounts_preset_change", args=[preset.pk]))
        after_limits = people.limits_of(preset.limits.all())
        rows = []
        for p in on_it:
            tools = people.tools_detail(p.tools or [], preset.tools or []) if list(p.tools or []) != list(preset.tools or []) else ""
            before_limits = people.limits_of(p.limits.all())
            limits = people.limits_detail(before_limits, after_limits) if before_limits != after_limits else ""
            space = f"{p.space_gb} GB → {preset.space_gb} GB" if p.space_gb != preset.space_gb else ""
            rows.append({"email": p.email, "url": person_url(p), "tools": tools, "limits": limits, "space": space,
                         "same": not (tools or limits or space)})
        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": f"Apply {preset.name} to everyone on it?",
            "preset": preset,
            "rows": rows,
            "changing": sum(not r["same"] for r in rows),
        }
        return TemplateResponse(request, "admin/accounts/preset/apply.html", context)


# ---- invitations ----

@admin.register(Invitation)
class InvitationAdmin(admin.ModelAdmin):
    list_display = ("person_email", "sent", "expires", "state_shown")
    list_select_related = ("person__user",)
    search_fields = ("person__user__email",)
    ordering = ("-sent",)
    actions = ["renew_invitations", "revoke_invitations"]

    @admin.display(ordering="person__user__email", description="email")
    def person_email(self, obj):
        return format_html('<a href="{}">{}</a>', person_url(obj.person_id), obj.person.email)

    @admin.display(description="state")
    def state_shown(self, obj):
        return obj.state

    def has_add_permission(self, request):
        return False  # invitations come from "Invite someone"

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False  # revoked and expired ones stay listed

    @admin.action(description="Renew selected invitations (a fresh 7 days, emailed again)")
    def renew_invitations(self, request, queryset):
        for inv in queryset.select_related("person__user"):
            if inv.accepted is not None:
                self.message_user(request, f"Nothing to renew for {inv.person.email}: already accepted.", messages.INFO)
                continue
            say_mail(self, request, inv.person.email, invites.renew(inv, request=request, site=_site(request)),
                     "Renewed for 7 days the invitation of {email}")

    @admin.action(description="Revoke selected invitations")
    def revoke_invitations(self, request, queryset):
        n = 0
        for inv in queryset.select_related("person__user"):
            if inv.state == "open":
                invites.revoke(inv, request=request)
                n += 1
        self.message_user(request, f"Revoked {n} invitation{'' if n == 1 else 's'}.", messages.SUCCESS)


# ---- audit log ----

class PersonEmailFilter(admin.SimpleListFilter):
    """Everything by or about one email (who did it, or whom it was done to)."""

    title = "person"
    parameter_name = "actor_email"

    def lookups(self, request, model_admin):
        emails = sorted(e.lower() for e in User.objects.exclude(email="").values_list("email", flat=True))
        chosen = self.value()
        if chosen and chosen not in emails:
            emails.append(chosen)  # someone deleted, or refused at sign-in
        return [(e, e) for e in emails]

    def queryset(self, request, queryset):
        value = self.value()
        if value:
            return queryset.filter(Q(actor_email=value) | Q(target=value))
        return queryset


class ReadOnly:
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditEntry)
class AuditEntryAdmin(ReadOnly, admin.ModelAdmin):
    list_display = ("time", "ip", "who", "action", "target", "detail")
    list_filter = ("action", PersonEmailFilter)
    search_fields = ("actor_email", "target", "detail")
    date_hierarchy = "time"

    def get_changelist_instance(self, request):
        """Look up everyone this page's rows name in one query, instead of one per row."""
        cl = super().get_changelist_instance(request)
        entries = list(cl.result_list)
        emails = {e.actor_email.lower() for e in entries if e.actor_email}
        found: dict[str, int] = {}
        if emails:
            for pk, email in (Person.objects.filter(user__email__in=emails).order_by("-pk")
                              .values_list("pk", "user__email")):
                found[email.lower()] = pk
        for e in entries:
            e.person_pk = found.get(e.actor_email.lower())
        return cl

    @admin.display(ordering="actor_email", description="who")
    def who(self, obj):
        if not obj.actor_email:
            return ""
        pk = getattr(obj, "person_pk", None)
        if pk is None:
            return obj.actor_email
        return format_html('<a href="{}">{}</a>', person_url(pk), obj.actor_email)


# ---- usage ----

PERIODS = (("3h", "Last 3 hours", timedelta(hours=3)), ("day", "Last day", timedelta(days=1)),
           ("week", "Last week", timedelta(days=7)))


class PeriodFilter(admin.SimpleListFilter):
    title = "period"
    parameter_name = "period"

    def lookups(self, request, model_admin):
        return [(key, label) for key, label, _ in PERIODS]

    def chosen(self) -> str:
        return self.value() if self.value() in {p[0] for p in PERIODS} else "week"

    def choices(self, changelist):
        # No "All": the usage view is always over one period, a week unless another is picked.
        for key, label in self.lookup_choices:
            yield {"selected": self.chosen() == key, "query_string": changelist.get_query_string({self.parameter_name: key}),
                   "display": label}

    def queryset(self, request, queryset):
        span = dict((k, d) for k, _, d in PERIODS)[self.chosen()]
        return queryset.filter(started__gte=timezone.now() - span)


class ToolFilter(admin.SimpleListFilter):
    title = "tool"
    parameter_name = "tool"

    def lookups(self, request, model_admin):
        used = set(model_admin.get_queryset(request).values_list("tool", flat=True).distinct())
        return sorted(((slug, title(slug)) for slug in used), key=lambda c: c[1].lower())

    def queryset(self, request, queryset):
        return queryset.filter(tool=self.value()) if self.value() else queryset


def disk_low() -> str:
    """The warning when the box is below its free-space floor, else ""."""
    where = Path(settings.JOBS_ROOT)
    while not where.exists() and where.parent != where:
        where = where.parent
    try:
        free = shutil.disk_usage(where).free
    except OSError:
        return ""
    floor = settings.DISK_FLOOR_BYTES
    if free >= floor:
        return ""
    return (f"Box disk below the {floor / 1024 ** 3:g} GB floor: {free / 1024 ** 3:.1f} GB free, "
            "so new runs are paused.")


def _sums(queryset, *group):
    return (queryset.values(*group)
            .annotate(runs=Count("id", filter=Q(state__in=COUNTED)), refused=Count("id", filter=Q(state="refused")),
                      cpu=Sum("cpu_s"), peak=Max("peak_mb"), disk=Sum("disk_bytes"))
            .order_by(*group))


@admin.register(RunRecord)
class RunRecordAdmin(ReadOnly, admin.ModelAdmin):
    list_display = ("started", "who", "tool_title", "state", "seconds", "cpu", "peak", "disk", "own_key")
    list_filter = (PeriodFilter, "state", ToolFilter)
    search_fields = ("email", "tool")
    list_select_related = ("person",)
    ordering = ("-started",)

    @admin.display(ordering="email", description="who")
    def who(self, obj):
        if obj.person_id:
            return format_html('<a href="{}">{}</a>', person_url(obj.person_id), obj.email or "(local admin)")
        return obj.email or "(local admin)"

    @admin.display(ordering="tool", description="tool")
    def tool_title(self, obj):
        return title(obj.tool)

    @admin.display(ordering="duration_s", description="seconds")
    def seconds(self, obj):
        return number(obj.duration_s)

    @admin.display(ordering="cpu_s", description="CPU seconds")
    def cpu(self, obj):
        return number(obj.cpu_s)

    @admin.display(ordering="peak_mb", description="peak MB")
    def peak(self, obj):
        return number(obj.peak_mb)

    @admin.display(ordering="disk_bytes", description="disk")
    def disk(self, obj):
        return megabytes(obj.disk_bytes)

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        context = getattr(response, "context_data", None)
        if not context or "cl" not in context:
            return response
        qs = context["cl"].queryset.order_by()
        per_person = []
        for r in _sums(qs, "email", "person_id"):
            per_person.append({**r, "name": r["email"] or "(local admin)",
                               "url": person_url(r["person_id"]) if r["person_id"] else "",
                               "disk_shown": megabytes(r["disk"]), "cpu_shown": number(r["cpu"]),
                               "peak_shown": number(r["peak"])})
        per_tool = [{**r, "name": title(r["tool"]), "disk_shown": megabytes(r["disk"]),
                     "cpu_shown": number(r["cpu"]), "peak_shown": number(r["peak"])} for r in _sums(qs, "tool")]
        labels = {k: label for k, label, _ in PERIODS}
        period = request.GET.get("period") if request.GET.get("period") in labels else "week"
        context.update(per_person=per_person, per_tool=per_tool, disk_low=disk_low(),
                       period_label=labels[period])
        return response
