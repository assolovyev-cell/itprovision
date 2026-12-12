"""Transactional FX job leases. Callers must commit each short operation separately."""


def claim(conn, lease_seconds):
    if not 1 <= lease_seconds <= 3600:
        raise ValueError("invalid FX job lease")
    conn.execute("""
        UPDATE fx.fx_jobs
           SET status='failed', safe_error_code='LEASE_EXHAUSTED', lease_token=NULL, lease_until=NULL
         WHERE status='running' AND lease_until<=clock_timestamp() AND attempts>=max_attempts
    """)
    return conn.execute("""
        WITH candidate AS (
            SELECT id FROM fx.fx_jobs AS ready
             WHERE attempts<max_attempts
               AND EXISTS (SELECT 1 FROM fx.fx_risk_states s WHERE s.scope_id=ready.scope_id)
               AND ((status IN ('pending','retry_wait') AND run_after<=clock_timestamp())
                 OR (status='running' AND lease_until<=clock_timestamp()))
             ORDER BY priority,run_after,id
             LIMIT 1 FOR UPDATE SKIP LOCKED
        )
        UPDATE fx.fx_jobs AS j
           SET status='running', attempts=attempts+1, lease_token=gen_random_uuid(),
               lease_until=clock_timestamp()+make_interval(secs=>%s),
               heartbeat_at=clock_timestamp(), safe_error_code=NULL
          FROM candidate, fx.fx_risk_states AS s
         WHERE j.id=candidate.id AND s.scope_id=j.scope_id
        RETURNING j.id,j.scope_id,j.generation,j.job_type,j.lease_token,j.attempts,
                  s.incident_epoch,s.policy_id
    """, (lease_seconds,)).fetchone()


def heartbeat(conn, job_id, token, lease_seconds):
    if not 1 <= lease_seconds <= 3600:
        raise ValueError("invalid FX job lease")
    return conn.execute("""
        UPDATE fx.fx_jobs
           SET heartbeat_at=clock_timestamp(),
               lease_until=clock_timestamp()+make_interval(secs=>%s)
         WHERE id=%s AND lease_token=%s AND status='running' AND lease_until>clock_timestamp()
    """, (lease_seconds, job_id, token)).rowcount == 1


def retry(conn, job_id, token):
    return conn.execute("""
        UPDATE fx.fx_jobs
           SET status=CASE WHEN attempts<max_attempts THEN 'retry_wait' ELSE 'failed' END,
               run_after=clock_timestamp()+make_interval(secs=>LEAST(300,5 * (1 << attempts))),
               lease_token=NULL, lease_until=NULL, safe_error_code='RECALC_FAILED'
         WHERE id=%s AND lease_token=%s AND status='running' AND lease_until>clock_timestamp()
    """, (job_id, token)).rowcount == 1


def finish(conn, job_id, token, *, incident_epoch, policy_id):
    """Acquire the job scope lock before fencing the result in this transaction."""
    conn.execute("""
        SELECT s.scope_id FROM fx.fx_risk_states AS s
          JOIN fx.fx_jobs AS j ON j.scope_id=s.scope_id
         WHERE j.id=%s FOR UPDATE OF s
    """, (job_id,)).fetchone()
    return conn.execute("""
        UPDATE fx.fx_jobs AS j
           SET status='success', lease_token=NULL, lease_until=NULL
          FROM fx.fx_risk_states AS s
         WHERE j.id=%s AND j.lease_token=%s AND j.status='running'
           AND j.lease_until>clock_timestamp() AND s.scope_id=j.scope_id
           AND s.generation=j.generation AND s.incident_epoch=%s AND s.policy_id=%s
    """, (job_id, token, incident_epoch, policy_id)).rowcount == 1
