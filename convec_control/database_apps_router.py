from django.conf import settings


class DatabaseAppsRouter(object):
    def db_for_read(self, model, **hints):
        _, _ = self, hints
        app_label = getattr(model, "_meta").app_label
        if app_label in settings.DATABASE_APPS_MAPPING:
            res = settings.DATABASE_APPS_MAPPING[app_label]
            return res
        return None

    def db_for_write(self, model, **hints):
        _, _ = self, hints
        app_label = getattr(model, "_meta").app_label
        if app_label in settings.DATABASE_APPS_MAPPING:
            return settings.DATABASE_APPS_MAPPING[app_label]
        return None

    def allow_relation(self, obj1, obj2, **hints):
        _, _ = self, hints
        db_obj1 = settings.DATABASE_APPS_MAPPING.get(getattr(obj1, "_mata").app_label)
        db_obj2 = settings.DATABASE_APPS_MAPPING.get(getattr(obj2, "_mata").app_label)
        if db_obj1 and db_obj2:
            if db_obj1 == db_obj2:
                return True
            else:
                return False
        return None

    def db_for_migrate(self, db, app_label, model_name=None, **hints):
        _, _, _ = self, model_name, hints
        if db in settings.DATABASE_APPS_MAPPING.values():
            return settings.DATABASE_APPS_MAPPING.get(app_label) == db
        elif app_label in settings.DATABASE_APPS_MAPPING:
            return False
        return None
