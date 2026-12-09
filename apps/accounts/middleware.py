from .audit_context import reset_audit_request_context, set_audit_request_context


class AuditActorMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        actor = getattr(request, 'user', None)
        if not actor or not actor.is_authenticated:
            actor = None
        token = set_audit_request_context(actor, request.META.get('REMOTE_ADDR'))
        try:
            return self.get_response(request)
        finally:
            reset_audit_request_context(token)
