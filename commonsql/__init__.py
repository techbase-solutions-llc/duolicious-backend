Q_UPDATE_VERIFICATION_LEVEL_ASSIGN = """
    verification_level_id = CASE
        WHEN EXISTS (
            SELECT
                1
            FROM
                photo
            WHERE
                person_id = person.id
            AND
                verified
        )
        THEN 3

        WHEN EXISTS (
            SELECT
                1
            FROM
                person p
            WHERE
                p.id = person.id
            AND
                p.verified_age
            AND
                p.verified_gender
        )
        THEN 2

        ELSE 1
    END
"""

Q_UPDATE_VERIFICATION_LEVEL = f"""
UPDATE
    person
SET
    {Q_UPDATE_VERIFICATION_LEVEL_ASSIGN}
WHERE
    id = %(person_id)s
"""

Q_UPDATE_LAST = """
WITH updated_person AS (
    UPDATE
        person
    SET
        last_online_time = NOW()
    WHERE
        uuid = %(person_uuid)s
    RETURNING
        id
), online_day AS (
    -- The Barbados days a person was online (TEC-1897, migration 0075):
    -- last_online_time keeps only the latest moment.
    INSERT INTO member_online_day (person_id, day, first_at, last_at)
    SELECT id, (NOW() AT TIME ZONE 'America/Barbados')::date, NOW(), NOW()
    FROM updated_person
    ON CONFLICT (person_id, day) DO UPDATE SET last_at = EXCLUDED.last_at
)
INSERT INTO presence_histogram (
    person_id,
    dow,
    hour,
    score,
    updated_at
)
SELECT
    id,
    EXTRACT(DOW  FROM (now() AT TIME ZONE 'UTC'))::smallint AS dow,
    EXTRACT(HOUR FROM (now() AT TIME ZONE 'UTC'))::smallint AS hour,
    1::FLOAT4 AS score,
    now() AS updated_at
FROM
    updated_person
ON CONFLICT (person_id, dow, hour) DO UPDATE SET
    score = presence_histogram.score + EXCLUDED.score,
    updated_at = EXCLUDED.updated_at
WHERE
    presence_histogram.updated_at < EXCLUDED.updated_at - INTERVAL '1 hour'
"""

Q_UPSERT_LAST_INTRO_NOTIFICATION_TIME = """
UPDATE
    person
SET
    intro_seconds = extract(epoch from now() + INTERVAL '5 seconds')::int
WHERE
    uuid = uuid_or_null(%(username)s)
"""

Q_UPSERT_LAST_CHAT_NOTIFICATION_TIME = """
UPDATE
    person
SET
    chat_seconds = extract(epoch from now() + INTERVAL '5 seconds')::int
WHERE
    uuid = uuid_or_null(%(username)s)
"""

Q_IS_ALLOWED_CLUB_NAME = """
WITH similar_banned_club AS (
    SELECT
        name
    FROM
        banned_club
    ORDER BY
        name <-> %()s
    LIMIT
        10
)
SELECT
    NOT EXISTS (
        SELECT
            1
        FROM
            similar_banned_club
        WHERE
            -- The exact club name is banned
            name = LOWER(%()s)
        OR
            -- The club name contains a banned word/phrase
            word_similarity(name, %()s) > 0.999
        AND
            -- The banned club name is distinctive enough not to trigger too
            -- many false positives when used as a word match
            (name ~ '[A-Za-z]{3}' OR name ~ '[^ ] [^ ]')
    ) AS is_allowed_club_name
"""

Q_COMPUTED_FLAIR = """
    SELECT
        COALESCE(
            array_agg(DISTINCT e ORDER BY e),
            ARRAY[]::TEXT[]
        ) AS computed_flair
    FROM (
        SELECT
            unnest(flair) AS e
        UNION
            SELECT 'gold' WHERE has_gold
        UNION
            SELECT CASE
                WHEN count_answers >= 1000 THEN 'q-and-a-1000'
                WHEN count_answers >=  500 THEN 'q-and-a-500'
                WHEN count_answers >=  200 THEN 'q-and-a-200'
            END
        UNION
            SELECT CASE
                WHEN sign_up_time <= now() - interval '1 year'  THEN 'one-year'
                WHEN sign_up_time <= now() - interval '1 month' THEN 'one-month'
                WHEN sign_up_time <= now() - interval '1 week'  THEN 'one-week'
            END
        UNION
            SELECT 'long-bio' WHERE length(about) >= 500
        UNION
            SELECT 'early-adopter' WHERE sign_up_time <= '2024-08-26 01:05:49'
        UNION
            SELECT 'gif' WHERE EXISTS (
                SELECT
                    1
                FROM
                    photo
                WHERE
                    photo.person_id = id
                AND
                    'gif' = ANY(photo.extra_exts)
            )
        UNION
            SELECT 'voice-bio' WHERE EXISTS (
                SELECT
                    1
                FROM
                    audio
                WHERE
                    audio.person_id = id
            )
    ) t
    WHERE
        e IS NOT NULL
"""


# 'Photos' in verification_level: a selfie check matched the member's own
# photos (Q_UPDATE_VERIFICATION_LEVEL_ASSIGN above, and the Bronze cron).
PHOTOS_VERIFICATION_LEVEL_ID = 3


def held_for_verification_sql(p: str) -> str:
    """SQL boolean: the person row aliased `p` is held for verification
    (TEC-2397). A flagged account (`verification_required`, set by a
    trustworthy report or a location update, and sticky) is held until a
    selfie check matches its photos (level 'Photos'). The one rule for the
    deck, the map, the matchmaker, the newcomers push, the visitors list and
    the chat send gate. The tier is not read: Gold from Stripe Identity alone
    does not lift a hold."""
    return (f"({p}.verification_required"
            f" AND {p}.verification_level_id < {PHOTOS_VERIFICATION_LEVEL_ID})")
