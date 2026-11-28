from testkit import containers

HEALTH = "/api/health/"


async def test_health_is_ok_when_postgres_and_redis_are_both_reachable(anonymous):
    """The probe canvas-api's own k8s readiness check hits -- both backing
    stores answered, so this pod is fit to receive traffic.
    """
    assert (await anonymous.get(HEALTH)).status_code == 204


async def test_health_reports_503_when_redis_is_unreachable(anonymous):
    """Postgres alone being up is not enough: stage 2 made Redis load-bearing
    for every claim, so a pod that cannot reach it is not actually ready.

    Pausing the container freezes Redis mid-connection, the way a hung or
    partitioned node does, so the probe's own one-second timeout is what
    answers.
    """
    redis = containers.container("redis").get_wrapped_container()
    redis.pause()
    try:
        assert (await anonymous.get(HEALTH)).status_code == 503
    finally:
        redis.unpause()
