"""Structured errors shared across catalog services and media decoding."""


class CatalogError(Exception):
    def __init__(self, code, message, status=422, fields=None, current_version=None):
        self.detail = {'code': code, 'message': message, 'fields': fields or []}
        if current_version is not None:
            self.detail['current_version'] = current_version
        self.status = status
        super().__init__(message)
