from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "utileefy.accounts"
    label = "accounts"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from django.contrib.auth.signals import user_logged_in

        from utileefy.accounts import access, signin

        # Fail at startup, not on the first request, when sign-in is half configured
        # or Google mode has no lasting data dir.
        access.check_startup()
        user_logged_in.connect(signin.remember_epoch, dispatch_uid="utileefy.accounts.remember_epoch")
