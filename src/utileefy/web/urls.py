from pathlib import Path

import django.contrib.admin
from django.conf import settings
from django.contrib import admin
from django.urls import path, re_path
from django.views.static import serve as serve_static

from utileefy.web import auth, views

urlpatterns = [
    path("", views.home, name="home"),
    path("auth/login", auth.login, name="login"),
    path("auth/callback", auth.callback, name="callback"),
    path("auth/logout", auth.logout, name="logout"),
    # Ahead of any admin.site.urls mount: the admin signs in with Google, never a password.
    path("admin/login/", auth.admin_login, name="admin-login"),
    path("admin/logout/", auth.logout, name="admin-logout"),
    path("admin/", admin.site.urls),
    path("tools/<slug:slug>", views.tool_page, name="tool"),
    path("history", views.history_page, name="history"),
    path("history/<str:job_id>", views.run_page, name="run"),
    path("about", views.about_page, name="about"),
    path("settings", views.settings_page, name="settings"),
    path("api/tools/<slug:slug>/run", views.api_tool_run),
    path("api/tools/<slug:slug>/estimate", views.api_tool_estimate),
    path("api/ops", views.api_ops),
    path("api/stage", views.api_stage),
    path("api/run/<str:kind>/<str:name>", views.api_run),
    path("api/runs/<str:job_id>", views.api_run_status),
    path("api/jobs/<str:job_id>/zip", views.api_zip),
    path("api/jobs/<str:job_id>", views.api_job_delete),
    path("api/jobs/<str:job_id>/files/<path:rel>", views.api_file),
    # Django admin's own css and js, served the same way as ours.
    re_path(r"^static/admin/(?P<path>.*)$", serve_static,
            {"document_root": Path(django.contrib.admin.__file__).parent / "static" / "admin"}),
    # The UI is local-only, so Django serves its few static files itself.
    re_path(r"^static/(?P<path>.*)$", serve_static, {"document_root": settings.STATICFILES_DIRS[0]}),
]
