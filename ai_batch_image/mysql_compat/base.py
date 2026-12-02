"""让 Django 6.1 连上本机的 MySQL 8.0。

Django 6.1 把版本下限写成了 8.4，但这套系统只用 JSON、事务和
SKIP LOCKED，这些在 MySQL 8.0.45 上都有。
"""

from django.db.backends.mysql.base import DatabaseWrapper as MySQLDatabaseWrapper
from django.db.backends.mysql.features import DatabaseFeatures as MySQLDatabaseFeatures
from django.utils.functional import cached_property


class DatabaseFeatures(MySQLDatabaseFeatures):
    @cached_property
    def minimum_database_version(self):
        if self.connection.mysql_is_mariadb:
            return (10, 11)
        return (8, 0)


class DatabaseWrapper(MySQLDatabaseWrapper):
    features_class = DatabaseFeatures
