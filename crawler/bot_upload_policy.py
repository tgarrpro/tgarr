"""Do not upload unverified bot resource candidates or observations."""
UNVERIFIED_RESOURCE_PATHS=frozenset({
 '/api/v1/bots/resource-candidates','/api/v1/bots/resource-candidates/presence',
 '/api/v1/bots/source-candidates','/api/v1/bots/source-candidates/presence',
 '/api/v1/bots/bootstrap-candidates','/api/v1/bots/bootstrap/observations',
 '/api/v1/bots/resources/observations','/api/v1/bots/sources/observations',
 '/api/v1/bots/resources/verification-tasks','/api/v1/bots/sources/verification-tasks',
 '/api/v1/bots/bootstrap/verification-tasks',
})

def assert_allowed(path):
    if path in UNVERIFIED_RESOURCE_PATHS:
        raise PermissionError('unverified bot resource upload disabled')
