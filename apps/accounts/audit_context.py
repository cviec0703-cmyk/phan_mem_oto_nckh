from contextvars import ContextVar


_request_context = ContextVar('audit_request_context', default=(None, None))


def set_audit_request_context(actor, ip_address):
    return _request_context.set((actor, ip_address))


def reset_audit_request_context(token):
    _request_context.reset(token)


def get_audit_request_context():
    return _request_context.get()
