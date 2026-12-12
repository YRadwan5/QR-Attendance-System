import hashlib
import hmac
import re
import secrets
import time

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


# =========================================================
# CONFIGURATION
# =========================================================

QR_INTERVAL = 3

MAX_SQLITE_INTEGER = 9223372036854775807

USER_PAGE_SIZE = 25

AUDIT_PAGE_SIZE = 50

AUDIT_RETENTION_DAYS = 90

AUDIT_CLEANUP_INTERVAL = 24 * 60 * 60

AUDIT_CLEANUP_BATCH_SIZE = 1000

ROSTER_PAGE_SIZE = 50

CAIRO = ZoneInfo("Africa/Cairo")


# =========================================================
# DATABASE MIGRATION HELPERS
# =========================================================

def table_columns(c, table):

    return {
        row[1]
        for row in c.execute(
            f"PRAGMA table_info({table})"
        )
    }


def table_exists(c, table):

    return bool(
        c.execute("""
            SELECT 1
            FROM sqlite_master
            WHERE type='table'
            AND name=?
        """, (
            table,
        )).fetchone()
    )


# =========================================================
# DATABASE MIGRATION
# =========================================================

def migrate(c):

    c.execute("""

        CREATE TABLE IF NOT EXISTS course_instructors (

            course INTEGER REFERENCES courses(id),

            instructor INTEGER REFERENCES users(id),

            PRIMARY KEY(course, instructor)

        )

    """)

    c.execute("""

        CREATE TABLE IF NOT EXISTS weeks (

            id INTEGER PRIMARY KEY,

            course INTEGER NOT NULL
                REFERENCES courses(id),

            number INTEGER NOT NULL,

            created INTEGER NOT NULL,

            closed INTEGER,

            UNIQUE(course, number)

        )

    """)

    c.execute("""

        CREATE UNIQUE INDEX IF NOT EXISTS
        one_open_week

        ON weeks(course)

        WHERE closed IS NULL

    """)

    columns = table_columns(
        c,
        "sessions"
    )

    if "week" not in columns:

        c.execute("""

            ALTER TABLE sessions

            ADD COLUMN week
                INTEGER REFERENCES weeks(id)

        """)

    if "group_code" not in columns:

        c.execute("""

            ALTER TABLE sessions

            ADD COLUMN group_code
                TEXT NOT NULL DEFAULT ''

        """)

    if "rotating" not in columns:

        c.execute("""

            ALTER TABLE sessions

            ADD COLUMN rotating
                INTEGER NOT NULL DEFAULT 0

        """)

    if "group_code" not in table_columns(
        c,
        "enrollments"
    ):

        c.execute("""

            ALTER TABLE enrollments

            ADD COLUMN group_code
                TEXT NOT NULL DEFAULT ''

        """)

    c.execute("""

        INSERT OR IGNORE INTO course_instructors

        SELECT
            id,
            instructor

        FROM courses

    """)

    # Migrate legacy attendance sessions.

    old_sessions = c.execute("""

        SELECT *

        FROM sessions

        WHERE week IS NULL

        ORDER BY created, id

    """).fetchall()

    for s in old_sessions:

        n = next_number(
            c,
            s["course"]
        )

        w = c.execute("""

            INSERT INTO weeks(

                course,
                number,
                created,
                closed

            )

            VALUES (?, ?, ?, ?)

        """, (

            s["course"],

            n,

            s["created"],

            min(
                s["expires"],
                int(time.time())
            )

        )).lastrowid

        c.execute("""

            UPDATE sessions

            SET
                week=?,
                active=0

            WHERE id=?

        """, (
            w,
            s["id"]
        ))

    # Group restriction migration.

    for table in (
        "weeks",
        "sessions"
    ):

        columns = table_columns(
            c,
            table
        )

        if "restrict_group" not in columns:

            c.execute(f"""

                ALTER TABLE {table}

                ADD COLUMN restrict_group

                INTEGER NOT NULL DEFAULT 0

            """)

    # Student group migration.

    if "group_code" not in table_columns(
        c,
        "users"
    ):

        c.execute("""

            ALTER TABLE users

            ADD COLUMN group_code

            TEXT NOT NULL DEFAULT ''

        """)

        c.execute("""

            UPDATE users

            SET group_code = COALESCE(

                (

                    SELECT CASE

                        WHEN COUNT(
                            DISTINCT e.group_code
                        )=1

                        THEN MIN(e.group_code)

                    END

                    FROM enrollments e

                    WHERE e.student=users.id

                    AND e.group_code<>''

                ),

                ''

            )

            WHERE role='student'

        """)

    # Historical weekly roster.

    had_roster = table_exists(
        c,
        "week_roster"
    )

    c.execute("""

        CREATE TABLE IF NOT EXISTS week_roster (

            week INTEGER REFERENCES weeks(id),

            student INTEGER REFERENCES users(id),

            group_code TEXT NOT NULL DEFAULT '',

            PRIMARY KEY(week, student)

        )

    """)

    if not had_roster:

        c.execute("""

            INSERT OR IGNORE INTO week_roster

            SELECT

                w.id,

                e.student,

                COALESCE(
                    NULLIF(e.group_code, ''),
                    u.group_code,
                    ''
                )

            FROM weeks w

            JOIN enrollments e
                ON e.course=w.course

            JOIN users u
                ON u.id=e.student

        """)

        c.execute("""

            INSERT OR IGNORE INTO week_roster

            SELECT

                s.week,

                a.student,

                COALESCE(u.group_code, '')

            FROM attendance a

            JOIN sessions s
                ON s.id=a.session

            JOIN users u
                ON u.id=a.student

        """)

        c.execute("""

            INSERT OR IGNORE INTO week_roster

            SELECT

                s.week,

                cr.student,

                COALESCE(u.group_code, '')

            FROM corrections cr

            JOIN sessions s
                ON s.id=cr.session

            JOIN users u
                ON u.id=cr.student

        """)

    # Recover historical attendance roster references
    # without replacing existing roster records.

    c.execute("""

        INSERT OR IGNORE INTO week_roster

        SELECT

            s.week,

            a.student,

            COALESCE(
                NULLIF(e.group_code, ''),
                u.group_code,
                ''
            )

        FROM attendance a

        JOIN sessions s
            ON s.id=a.session

        JOIN users u
            ON u.id=a.student

        LEFT JOIN enrollments e

            ON e.course=s.course

            AND e.student=a.student

        WHERE s.week IS NOT NULL

    """)

    c.execute("""

        INSERT OR IGNORE INTO week_roster

        SELECT

            s.week,

            cr.student,

            COALESCE(
                NULLIF(e.group_code, ''),
                u.group_code,
                ''
            )

        FROM corrections cr

        JOIN sessions s
            ON s.id=cr.session

        JOIN users u
            ON u.id=cr.student

        LEFT JOIN enrollments e

            ON e.course=s.course

            AND e.student=cr.student

        WHERE s.week IS NOT NULL

    """)
    # Preserve original attendance when revoked.

    c.execute("""
        CREATE TABLE IF NOT EXISTS attendance_revocations (

            session INTEGER NOT NULL,

            student INTEGER NOT NULL,

            reviewer INTEGER NOT NULL,

            reason TEXT NOT NULL,

            revoked_at INTEGER NOT NULL,

            PRIMARY KEY(session, student),

            FOREIGN KEY(session, student)

                REFERENCES attendance(session, student)

                ON DELETE CASCADE

        )
    """)
    # Database indexes.

    indexes = (

        """
        CREATE INDEX IF NOT EXISTS
        sessions_week
        ON sessions(week)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        attendance_student
        ON attendance(student)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_course_instructors_instructor
        ON course_instructors(instructor, course)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_sessions_week_group
        ON sessions(week, group_code, active)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_sessions_course
        ON sessions(course)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_corrections_reviewer
        ON corrections(reviewer)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_users_role_group
        ON users(role, group_code)
        """

    )

    for statement in indexes:

        c.execute(statement)


# =========================================================
# COURSE WEEK NUMBER
# =========================================================

def next_number(c, course):

    number = c.execute("""

        SELECT COALESCE(MAX(number), 0) + 1

        FROM weeks

        WHERE course=?

    """, (
        course,
    )).fetchone()[0]

    if (

        not isinstance(number, int)

        or number < 1

        or number > MAX_SQLITE_INTEGER

    ):

        raise ValueError(
            "Invalid weekly session number."
        )

    return number


# =========================================================
# GROUP VALIDATION
# =========================================================

def group_code(value):

    value = str(
        value or ""
    ).strip().upper()

    if not re.fullmatch(

        r"G?[1-9][0-9]{0,2}-[1-9][0-9]{0,2}",

        value

    ):

        raise ValueError(
            "Enter group as 1-2 (G1-2)."
        )

    return (
        "G"
        + value.removeprefix("G")
    )


# =========================================================
# START WEEK
# =========================================================

def start_week(
    c,
    course,
    restrict_group=False
):

    existing = c.execute("""

        SELECT 1

        FROM weeks

        WHERE course=?

        AND closed IS NULL

    """, (
        course,
    )).fetchone()

    if existing:

        raise ValueError(
            "Finish the current weekly session first."
        )

    wid = c.execute("""

        INSERT INTO weeks (

            course,
            number,
            created,
            restrict_group

        )

        VALUES (?, ?, ?, ?)

    """, (

        course,

        next_number(
            c,
            course
        ),

        int(time.time()),

        int(restrict_group)

    )).lastrowid

    # Snapshot every currently enrolled student.

    c.execute("""

        INSERT INTO week_roster

        SELECT

            ?,

            e.student,

            u.group_code

        FROM enrollments e

        JOIN users u
            ON u.id=e.student

        WHERE e.course=?

    """, (
        wid,
        course
    ))

    return wid


# =========================================================
# START GROUP SESSION
# =========================================================

def start_group(
    c,
    course,
    group,
    minutes,
    restrict_group=False
):

    group = group_code(group)

    if (

        not isinstance(minutes, int)

        or isinstance(minutes, bool)

        or not 1 <= minutes <= 180

    ):

        raise ValueError(
            "Duration must be 1–180 minutes."
        )

    week = c.execute("""

        SELECT id

        FROM weeks

        WHERE course=?

        AND closed IS NULL

    """, (
        course,
    )).fetchone()

    if not week:

        raise ValueError(
            "Start a weekly session first."
        )
    valid_group = c.execute("""
        SELECT 1
        FROM week_roster
        WHERE week=?
        AND group_code=?
        LIMIT 1
    """, (
        week["id"],
        group
    )).fetchone()

    if not valid_group:
        raise ValueError(
            f"Group {group} does not exist "
            "in this weekly roster."
        )
    now = int(time.time())

    # Prevent duplicate group sessions within the same week.

    existing = c.execute("""
        SELECT 1
        FROM sessions
        WHERE week=?
        AND group_code=?
        LIMIT 1
    """, (
        week["id"],
        group
    )).fetchone()

    if existing:
        raise ValueError(
            f"A session for {group} has already been "
            "created this week."
        )

    session_id = c.execute("""

        INSERT INTO sessions (

            course,

            created,

            expires,

            token,

            week,

            group_code,

            rotating,

            restrict_group

        )

        VALUES (?, ?, ?, ?, ?, ?, 1, ?)

    """, (

        course,

        now,

        now + minutes * 60,

        secrets.token_urlsafe(32),

        week["id"],

        group,

        int(restrict_group)

    )).lastrowid

    return session_id


# =========================================================
# FINISH WEEK
# =========================================================

def finish_week(c, week):

    row = c.execute("""

        SELECT closed

        FROM weeks

        WHERE id=?

    """, (
        week,
    )).fetchone()

    if not row:

        raise ValueError(
            "Weekly session not found."
        )

    if row["closed"] is not None:

        raise ValueError(
            "Weekly session already finished."
        )

    has_session = c.execute("""

        SELECT 1

        FROM sessions

        WHERE week=?

        LIMIT 1

    """, (
        week,
    )).fetchone()

    if not has_session:

        raise ValueError(
            "Start at least one group before finishing the week."
        )

    updated = c.execute("""

        UPDATE weeks

        SET closed=?

        WHERE id=?

        AND closed IS NULL

    """, (
        int(time.time()),
        week
    ))

    if updated.rowcount != 1:

        raise ValueError(
            "Weekly session already finished."
        )

    c.execute("""

        UPDATE sessions

        SET active=0

        WHERE week=?

    """, (
        week,
    ))


# =========================================================
# ROTATING QR TOKEN
# =========================================================

def qr_token(s, at=None):

    timestamp = (
        time.time()
        if at is None
        else at
    )

    slot = (
        int(timestamp)
        // QR_INTERVAL
    )

    message = (
        f"{s['id']}:{slot}"
    ).encode()

    signature = hmac.new(

        s["token"].encode(),

        message,

        hashlib.sha256

    ).hexdigest()[:32]

    return (
        f"Q{s['id']}.{slot}.{signature}"
    )


# =========================================================
# QR VALIDATION
# =========================================================

def resolve(c, token, now):

    if (

        not isinstance(token, str)

        or len(token) > 512

    ):

        raise ValueError(
            "Invalid QR code."
        )

    match = re.fullmatch(

        r"Q([0-9]{1,19})\.([0-9]{1,12})\.([0-9a-f]{32})",

        token

    )

    if not match:

        raise ValueError(
            "Invalid QR code."
        )

    session_id = int(
        match[1]
    )

    if not (
        1 <= session_id <= MAX_SQLITE_INTEGER
    ):

        raise ValueError(
            "Invalid QR code."
        )

    s = c.execute("""

        SELECT

            s.*,

            w.closed,

            w.restrict_group
                AS week_restrict_group

        FROM sessions s

        JOIN weeks w
            ON w.id=s.week

        WHERE s.id=?

        AND w.course=s.course

    """, (
        session_id,
    )).fetchone()

    if not s:

        raise ValueError(
            "Invalid QR code."
        )

    if (

        s["closed"] is not None

        or not s["active"]

        or not (
            s["created"] <= now < s["expires"]
        )

    ):

        raise ValueError(
            "Session has ended or expired."
        )

    slot = int(
        match[2]
    )

    current_slot = (
        int(now)
        // QR_INTERVAL
    )

    # Accept the current interval and the immediately
    # previous interval to tolerate network latency.

    allowed_slots = (

        current_slot,

        current_slot - 1

    )

    if slot not in allowed_slots:

        raise ValueError(
            "Invalid QR code. Please scan again."
        )

    expected = qr_token(

        s,

        slot * QR_INTERVAL

    )

    if not hmac.compare_digest(
        token,
        expected
    ):

        raise ValueError(
            "Invalid QR code. Please scan again."
        )

    return s


# =========================================================
# STUDENT ATTENDANCE HISTORY
# =========================================================

def history(c, student):

    return c.execute("""

        SELECT

            w.id AS week_id,

            w.number,

            w.created,

            w.closed,

            co.code,

            co.name,

            e.group_code,

            COALESCE(

                (

                    SELECT MIN(s.id)

                    FROM sessions s

                    WHERE s.week=w.id

                    AND (

                        s.group_code=e.group_code

                        OR e.group_code=''

                    )

                ),

                (

                    SELECT MIN(s.id)

                    FROM sessions s

                    WHERE s.week=w.id

                )

            ) AS id,

            (

                SELECT MIN(a.recorded)

                FROM attendance a

                JOIN sessions s
                    ON s.id=a.session

                WHERE s.week=w.id

                AND a.student=e.student

            ) AS recorded,

            (

                SELECT s.group_code

                FROM attendance a

                JOIN sessions s
                    ON s.id=a.session

                WHERE s.week=w.id

                AND a.student=e.student

                ORDER BY

                    a.recorded,

                    a.session

                LIMIT 1

            ) AS attended_group,

            (

                SELECT cr.status

                FROM corrections cr

                JOIN sessions s
                    ON s.id=cr.session

                WHERE s.week=w.id

                AND cr.student=e.student

                ORDER BY cr.id DESC

                LIMIT 1

                        ) AS correction,

            EXISTS (

                SELECT 1

                FROM attendance_revocations ar

                JOIN sessions s
                    ON s.id=ar.session

                WHERE s.week=w.id

                AND ar.student=e.student

            ) AS revoked

        FROM week_roster e

        JOIN weeks w
            ON w.id=e.week

        JOIN courses co
            ON co.id=w.course

        WHERE e.student=?

        ORDER BY

            w.created DESC,

            w.id DESC

    """, (
        student,
    )).fetchall()


# =========================================================
# DELETE COURSE
# =========================================================

def delete_course(
    c,
    course,
    uid
):

    removed = c.execute("""

        DELETE FROM course_instructors

        WHERE course=?

        AND instructor=?

    """, (
        course,
        uid
    ))

    if removed.rowcount != 1:

        raise ValueError(
            "Course not found or access denied."
        )

    other = c.execute("""

        SELECT instructor

        FROM course_instructors

        WHERE course=?

        ORDER BY instructor

        LIMIT 1

    """, (
        course,
    )).fetchone()

    # Keep all course data while at least one
    # instructor still owns the course.

    if other:

        c.execute("""

            UPDATE courses

            SET instructor=?

            WHERE id=?

        """, (
            other[0],
            course
        ))

        return (
            "Course removed from your account. "
            "Shared data retained."
        )

    # The last instructor removed the course.
    # Delete related data in foreign-key order.

    for table in (
        "corrections",
        "attendance"
    ):

        c.execute(f"""

            DELETE FROM {table}

            WHERE session IN (

                SELECT id

                FROM sessions

                WHERE course=?

            )

        """, (
            course,
        ))

    c.execute("""

        DELETE FROM sessions

        WHERE course=?

    """, (
        course,
    ))

    c.execute("""

        DELETE FROM week_roster

        WHERE week IN (

            SELECT id

            FROM weeks

            WHERE course=?

        )

    """, (
        course,
    ))

    c.execute("""

        DELETE FROM weeks

        WHERE course=?

    """, (
        course,
    ))

    c.execute("""

        DELETE FROM enrollments

        WHERE course=?

    """, (
        course,
    ))

    c.execute("""

        DELETE FROM courses

        WHERE id=?

    """, (
        course,
    ))

    return (
        "Course and all associated data deleted."
    )


# =========================================================
# DATABASE ATTENDANCE PROTECTION
# =========================================================

def install_attendance_guards(c):

    c.execute("""

        CREATE TRIGGER IF NOT EXISTS

        prevent_duplicate_weekly_attendance

        BEFORE INSERT ON attendance

        FOR EACH ROW

        WHEN EXISTS (

            SELECT 1

            FROM attendance a

            JOIN sessions existing_session
                ON existing_session.id=a.session

            JOIN sessions new_session
                ON new_session.id=NEW.session

            WHERE a.student=NEW.student

            AND existing_session.week=new_session.week

        )

        BEGIN

            SELECT RAISE(

                ABORT,

                'Attendance already recorded.'

            );

        END

    """)

    c.execute("""

        CREATE TRIGGER IF NOT EXISTS

        prevent_duplicate_weekly_attendance_update

        BEFORE UPDATE OF session, student

        ON attendance

        FOR EACH ROW

        WHEN EXISTS (

            SELECT 1

            FROM attendance a

            JOIN sessions existing_session
                ON existing_session.id=a.session

            JOIN sessions new_session
                ON new_session.id=NEW.session

            WHERE a.student=NEW.student

            AND existing_session.week=new_session.week

            AND NOT (

                a.session=OLD.session

                AND a.student=OLD.student

            )

        )

        BEGIN

            SELECT RAISE(

                ABORT,

                'Attendance already recorded.'

            );

        END

    """)

    indexes = (

        """
        CREATE INDEX IF NOT EXISTS
        idx_attendance_student_session
        ON attendance(student, session)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_week_roster_student
        ON week_roster(student, week)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_corrections_student_session
        ON corrections(student, session)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_weeks_course_created
        ON weeks(course, created)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_enrollments_student
        ON enrollments(student)
        """

    )

    for statement in indexes:

        c.execute(statement)


# =========================================================
# ACTIVITY LOG INSTALLATION
# =========================================================

def install_audit_log(c):

    c.execute("""

        CREATE TABLE IF NOT EXISTS audit_log (

            id INTEGER PRIMARY KEY,

            actor_id INTEGER,

            actor_role TEXT NOT NULL,

            action TEXT NOT NULL,

            target TEXT,

            created INTEGER NOT NULL,

            actor_name_snapshot TEXT

        )

    """)

    columns = table_columns(
        c,
        "audit_log"
    )

    if "actor_name_snapshot" not in columns:

        c.execute("""

            ALTER TABLE audit_log

            ADD COLUMN actor_name_snapshot TEXT

        """)

    indexes = (

        """
        CREATE INDEX IF NOT EXISTS
        idx_audit_log_created
        ON audit_log(created)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_audit_log_action
        ON audit_log(action)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_audit_log_actor
        ON audit_log(actor_id)
        """,

        """
        CREATE INDEX IF NOT EXISTS
        idx_audit_log_action_created
        ON audit_log(action, created)
        """

    )

    for statement in indexes:

        c.execute(statement)

    # Prevent modification of historical activity.

    c.execute("""

        CREATE TRIGGER IF NOT EXISTS

        prevent_audit_log_update

        BEFORE UPDATE ON audit_log

        FOR EACH ROW

        BEGIN

            SELECT RAISE(

                ABORT,

                'Activity Log records cannot be modified.'

            );

        END

    """)

    # Internal maintenance state.

    c.execute("""

        CREATE TABLE IF NOT EXISTS audit_maintenance (

            id INTEGER PRIMARY KEY CHECK(id=1),

            last_cleanup INTEGER NOT NULL DEFAULT 0,

            allow_cleanup INTEGER NOT NULL DEFAULT 0,

            cutoff INTEGER NOT NULL DEFAULT 0

        )

    """)

    c.execute("""

        INSERT OR IGNORE INTO audit_maintenance(id)

        VALUES(1)

    """)

    c.execute("""

        UPDATE audit_maintenance

        SET

            allow_cleanup=0,

            cutoff=0

        WHERE id=1

    """)

    # Replace the old deletion trigger.

    c.execute("""

        DROP TRIGGER IF EXISTS prevent_audit_log_delete

    """)

    c.execute("""

        CREATE TRIGGER prevent_audit_log_delete

        BEFORE DELETE ON audit_log

        FOR EACH ROW

        WHEN NOT EXISTS (

            SELECT 1

            FROM audit_maintenance

            WHERE id=1

            AND allow_cleanup=1

            AND OLD.created < cutoff

        )

        BEGIN

            SELECT RAISE(

                ABORT,

                'Activity Log records cannot be deleted.'

            );

        END

    """)

    # Prevent replacing an existing activity record.

    c.execute("""

        CREATE TRIGGER IF NOT EXISTS

        prevent_audit_log_replace

        BEFORE INSERT ON audit_log

        FOR EACH ROW

        WHEN EXISTS (

            SELECT 1

            FROM audit_log

            WHERE id=NEW.id

        )

        BEGIN

            SELECT RAISE(

                ABORT,

                'Activity Log records cannot be replaced.'

            );

        END

    """)


# =========================================================
# RECORD ACTIVITY
# =========================================================

def record_audit(
    c,
    actor,
    action,
    target=""
):

    actor_id = None

    actor_role = "anonymous"

    actor_name = "Anonymous"

    if actor is not None:

        try:

            actor_id = actor["id"]

        except (
            KeyError,
            IndexError,
            TypeError
        ):

            actor_id = None

        try:

            actor_role = str(
                actor["role"]
            )[:50]

        except (
            KeyError,
            IndexError,
            TypeError
        ):

            actor_role = "anonymous"

        if actor_id is not None:

            account = c.execute("""

                SELECT name

                FROM users

                WHERE id=?

            """, (
                actor_id,
            )).fetchone()

            if account:

                actor_name = account["name"]

            else:

                actor_name = (
                    f"Deleted Account #{actor_id}"
                )

    action = str(
        action or "unknown"
    ).strip()[:100]

    target_limit = (
        1500
        if action == "revoke_attendance"
        else 250
    )

    target = str(
        target or ""
    ).strip()[:target_limit]

    if action in (

        "login_failed",

        "account_locked"

    ):

        if actor_id is not None:

            actor_name = (
                f"Attempted account: {actor_name}"
            )

    # The transaction is managed by app.py.
    # Do not commit independently.

    c.execute("""

        INSERT INTO audit_log (

            actor_id,

            actor_role,

            action,

            target,

            created,

            actor_name_snapshot

        )

        VALUES (?, ?, ?, ?, ?, ?)

    """, (

        actor_id,

        actor_role,

        action,

        target,

        int(time.time()),

        actor_name[:200]

    ))


# =========================================================
# PAGINATION VALIDATION
# =========================================================

def page_number(value):

    try:

        page = int(value)

        return max(
            1,
            min(100000, page)
        )

    except (

        ValueError,

        TypeError,

        OverflowError

    ):

        return 1


def pagination(total, page, page_size):

    pages = max(

        1,

        (
            total + page_size - 1
        ) // page_size

    )

    page = min(

        page_number(page),

        pages

    )

    offset = (
        page - 1
    ) * page_size

    return (
        page,
        pages,
        offset
    )


# =========================================================
# ACTIVITY LOG PAGINATION
# =========================================================

def audit_page(c, params):

    search = str(

        params.get(
            "audit_search",
            ""
        )

    ).strip()[:100]

    action = str(

        params.get(
            "audit_action",
            ""
        )

    ).strip()[:100]

    day = str(

        params.get(
            "audit_date",
            ""
        )

    ).strip()[:10]

    page = page_number(

        params.get(
            "audit_page",
            1
        )

    )

    conditions = []

    values = []

    actor_name_sql = """

        COALESCE(

            a.actor_name_snapshot,

            CASE

                WHEN a.actor_id IS NULL

                    THEN 'Anonymous'

                ELSE

                    'Historical Account #' ||

                    CAST(a.actor_id AS TEXT)

            END

        )

    """

    if search:

        conditions.append(f"""

            (

                CAST(a.actor_id AS TEXT)=?

                OR INSTR(

                    LOWER({actor_name_sql}),

                    LOWER(?)

                ) > 0

                OR INSTR(

                    LOWER(COALESCE(a.target, '')),

                    LOWER(?)

                ) > 0

            )

        """)

        values.extend([

            search,

            search,

            search

        ])

    if action:

        conditions.append(
            "a.action=?"
        )

        values.append(action)

    if day:

        try:

            if not re.fullmatch(

                r"\d{4}-\d{2}-\d{2}",

                day

            ):

                raise ValueError

            selected = date.fromisoformat(day)

            start = datetime(

                selected.year,

                selected.month,

                selected.day,

                tzinfo=CAIRO

            )

            end = start + timedelta(
                days=1
            )

            conditions.append(

                "a.created>=? AND a.created<?"

            )

            values.extend([

                int(start.timestamp()),

                int(end.timestamp())

            ])

        except (

            ValueError,

            OverflowError,

            OSError

        ):

            day = ""

    where = (

        " WHERE " + " AND ".join(conditions)

        if conditions

        else ""

    )

    base_query = """

        FROM audit_log a

    """

    total = c.execute(

        "SELECT COUNT(*) "
        + base_query
        + where,

        values

    ).fetchone()[0]

    page, pages, offset = pagination(

        total,

        page,

        AUDIT_PAGE_SIZE

    )

    rows = c.execute(

        f"""

            SELECT

                a.*,

                {actor_name_sql} AS actor_name

        """

        + base_query

        + where

        + """

            ORDER BY a.id DESC

            LIMIT ? OFFSET ?

        """,

        values + [

            AUDIT_PAGE_SIZE,

            offset

        ]

    ).fetchall()

    actions = c.execute("""

        SELECT DISTINCT action

        FROM audit_log

        ORDER BY action

    """).fetchall()

    return {

        "audit_rows": rows,

        "audit_total": total,

        "audit_page": page,

        "audit_pages": pages,

        "audit_actions": actions,

        "audit_search": search,

        "audit_action": action,

        "audit_date": day

    }


# =========================================================
# ADMIN USERS PAGINATION
# =========================================================

def admin_users_page(c, params):

    search = str(

        params.get(
            "user_search",
            ""
        )

    ).strip()[:150]

    role = str(

        params.get(
            "user_role",
            ""
        )

    )

    group = str(

        params.get(
            "user_group",
            ""
        )

    ).strip()[:30]

    if role not in (

        "",

        "student",

        "instructor",

        "admin"

    ):

        role = ""

    if role in (

        "admin",

        "instructor"

    ):

        group = ""

    page = page_number(

        params.get(
            "user_page",
            1
        )

    )

    conditions = []

    values = []

    if search:

        conditions.append("""

            (

                INSTR(

                    LOWER(name),

                    LOWER(?)

                ) > 0

                OR INSTR(

                    LOWER(email),

                    LOWER(?)

                ) > 0

                OR INSTR(

                    LOWER(COALESCE(student_id, '')),

                    LOWER(?)

                ) > 0

                OR CAST(id AS TEXT)=?

            )

        """)

        values.extend([

            search,

            search,

            search,

            search

        ])

    if role:

        conditions.append(
            "role=?"
        )

        values.append(role)

    if group:

        conditions.append(
            "role='student'"
        )

        if group == "unassigned":

            conditions.append(

                "COALESCE(group_code, '')=''"

            )

        else:

            conditions.append(
                "group_code=?"
            )

            values.append(group)

    where = (

        " WHERE " + " AND ".join(conditions)

        if conditions

        else ""

    )

    total = c.execute(

        "SELECT COUNT(*) FROM users"
        + where,

        values

    ).fetchone()[0]

    page, pages, offset = pagination(

        total,

        page,

        USER_PAGE_SIZE

    )

    users = c.execute(

        """

            SELECT

                id,

                name,

                email,

                role,

                student_id,

                group_code

            FROM users

        """

        + where

        + """

            ORDER BY id

            LIMIT ? OFFSET ?

        """,

        values + [

            USER_PAGE_SIZE,

            offset

        ]

    ).fetchall()

    groups = c.execute("""

        SELECT DISTINCT group_code

        FROM users

        WHERE role='student'

        AND COALESCE(group_code, '')<>''

        ORDER BY group_code

    """).fetchall()

    replacement_teachers = c.execute("""

        SELECT

            id,

            name,

            role

        FROM users

        WHERE role='instructor'

        ORDER BY name, id

    """).fetchall()

    return {

        "users": users,

        "user_total": total,

        "user_page": page,

        "user_pages": pages,

        "user_search": search,

        "user_role": role,

        "user_group": group,

        "user_groups": groups,

        "replacement_teachers": replacement_teachers

    }


# =========================================================
# V4 — INSTRUCTOR COURSE ROSTER PAGINATION
# =========================================================

def instructor_roster_page(
    c,
    instructor,
    course,
    params
):

    if (

        not isinstance(instructor, int)

        or isinstance(instructor, bool)

        or not 1 <= instructor <= MAX_SQLITE_INTEGER

        or not isinstance(course, int)

        or isinstance(course, bool)

        or not 1 <= course <= MAX_SQLITE_INTEGER

    ):

        raise ValueError(
            "Invalid course or instructor."
        )

    authorized = c.execute("""

        SELECT 1

        FROM course_instructors

        WHERE course=?

        AND instructor=?

    """, (

        course,

        instructor

    )).fetchone()

    if not authorized:

        raise ValueError(
            "Course not found or access denied."
        )

    # Each course has its own independent page and filters.

    page = page_number(

        params.get(

            f"roster_page_{course}",

            1

        )

    )

    search = str(

        params.get(

            f"roster_search_{course}",

            ""

        )

    ).strip()[:150]

    group = str(

        params.get(

            f"roster_group_{course}",

            ""

        )

    ).strip()[:30]

    conditions = [

        "e.course=?",

        """

        EXISTS (

            SELECT 1

            FROM course_instructors ci

            WHERE ci.course=e.course

            AND ci.instructor=?

        )

        """

    ]

    values = [

        course,

        instructor

    ]

    if search:

        conditions.append("""

            (

                INSTR(

                    LOWER(u.name),

                    LOWER(?)

                ) > 0

                OR INSTR(

                    LOWER(COALESCE(u.student_id, '')),

                    LOWER(?)

                ) > 0

                OR INSTR(

                    LOWER(u.email),

                    LOWER(?)

                ) > 0

            )

        """)

        values.extend([

            search,

            search,

            search

        ])

    if group:

        if group == "unassigned":

            conditions.append(

                "COALESCE(u.group_code, '')=''"

            )

        else:

            conditions.append(
                "u.group_code=?"
            )

            values.append(group)

    base_query = """

        FROM enrollments e

        JOIN users u
            ON u.id=e.student

    """

    where = (

        " WHERE "

        + " AND ".join(conditions)

    )

    total = c.execute(

        "SELECT COUNT(*) "

        + base_query

        + where,

        values

    ).fetchone()[0]

    page, pages, offset = pagination(

        total,

        page,

        ROSTER_PAGE_SIZE

    )

    rows = c.execute(

        """

        SELECT

            e.course,

            u.name,

            u.student_id,

            u.group_code

        """

        + base_query

        + where

        + """

        ORDER BY

            u.name COLLATE NOCASE,

            u.id

        LIMIT ? OFFSET ?

        """,

        values + [

            ROSTER_PAGE_SIZE,

            offset

        ]

    ).fetchall()

    groups = c.execute("""

        SELECT DISTINCT

            u.group_code

        FROM enrollments e

        JOIN users u
            ON u.id=e.student

        WHERE e.course=?

        AND COALESCE(u.group_code, '')<>''

        AND EXISTS (

            SELECT 1

            FROM course_instructors ci

            WHERE ci.course=e.course

            AND ci.instructor=?

        )

        ORDER BY u.group_code

    """, (

        course,

        instructor

    )).fetchall()

    return {

        "course": course,

        "rows": rows,

        "total": total,

        "page": page,

        "pages": pages,

        "page_size": ROSTER_PAGE_SIZE,

        "search": search,

        "group": group,

        "groups": groups

    }


# =========================================================
# V4 — ALL INSTRUCTOR ROSTERS
# =========================================================

def instructor_rosters(
    c,
    instructor,
    courses,
    params
):

    rows = []

    metadata = {}

    for course in courses:

        course_id = course["id"]

        result = instructor_roster_page(

            c,

            instructor,

            course_id,

            params

        )

        rows.extend(
            result["rows"]
        )

        metadata[course_id] = {

            "total": result["total"],

            "page": result["page"],

            "pages": result["pages"],

            "page_size": result["page_size"],

            "search": result["search"],

            "group": result["group"],

            "groups": result["groups"]

        }

    return {

        "roster": rows,

        "roster_pagination": metadata

    }

# =========================================================
# AUTOMATIC AUDIT LOG RETENTION
# =========================================================

def cleanup_audit_log(c):

    now = int(time.time())

    cutoff = now - (
        AUDIT_RETENTION_DAYS * 86400
    )

    state = c.execute("""

        SELECT last_cleanup

        FROM audit_maintenance

        WHERE id=1

    """).fetchone()

    if state is None:

        raise RuntimeError(
            "Audit maintenance is not initialized."
        )

    # Run once every 24 hours after a completed cleanup.

    if (
        now - state["last_cleanup"]
        < AUDIT_CLEANUP_INTERVAL
    ):

        return True

    # Temporarily authorize retention cleanup.

    c.execute("""

        UPDATE audit_maintenance

        SET

            allow_cleanup=1,

            cutoff=?

        WHERE id=1

    """, (
        cutoff,
    ))

    try:

        # Delete a bounded number of old records.
        # Avoid a long database write transaction.

        c.execute("""

            DELETE FROM audit_log

            WHERE id IN (

                SELECT id

                FROM audit_log

                WHERE created < ?

                ORDER BY created, id

                LIMIT ?

            )

        """, (

            cutoff,

            AUDIT_CLEANUP_BATCH_SIZE

        ))

        remaining = c.execute("""

            SELECT 1

            FROM audit_log

            WHERE created < ?

            LIMIT 1

        """, (
            cutoff,
        )).fetchone()

        completed = remaining is None

        if completed:

            c.execute("""

                UPDATE audit_maintenance

                SET last_cleanup=?

                WHERE id=1

            """, (
                now,
            ))

        return completed

    finally:

        # Always restore deletion protection.

        c.execute("""

            UPDATE audit_maintenance

            SET

                allow_cleanup=0,

                cutoff=0

            WHERE id=1

        """)

def revoke_attendance(
    c,
    instructor,
    course,
    week,
    student_id,
    reason,
    expected_session,
    expected_student
):

    reason = str(reason or "").strip()

    if not 1 <= len(reason) <= 1000:

        raise ValueError(
            "A valid revocation reason is required."
        )

    result = lookup_attendance(
        c,
        instructor,
        course,
        week,
        student_id
    )

    if result["status"] == "Revoked":

        raise ValueError(
            "Attendance has already been revoked."
        )

    if result["status"] != "Present":

        raise ValueError(
            "No attendance record found "
            "for this student in the selected week."
        )

    if (

        result["session"] != str(expected_session)

        or result["student"] != str(expected_student)

    ):

        raise ValueError(
            "Attendance record has changed. "
            "Search for the student again."
        )

    c.execute("""

        INSERT INTO attendance_revocations(

            session,

            student,

            reviewer,

            reason,

            revoked_at

        )

        VALUES (?, ?, ?, ?, ?)

    """, (

        expected_session,

        expected_student,

        instructor,

        reason,

        int(time.time())

    ))

    return result

# =========================================================
# V6 — DYNAMIC COURSE GROUPS
# =========================================================

def available_session_groups(c, course):

    rows = c.execute("""

        SELECT DISTINCT r.group_code

        FROM week_roster r

        JOIN weeks w
            ON w.id=r.week

        WHERE w.course=?

        AND w.closed IS NULL

        AND r.group_code<>''

        AND NOT EXISTS (

            SELECT 1

            FROM sessions s

            WHERE s.week=w.id

            AND s.group_code=r.group_code

        )

        ORDER BY r.group_code

    """, (
        course,
    )).fetchall()

    return [
        row["group_code"]
        for row in rows
    ]


def available_report_groups(c, course):

    rows = c.execute("""

        SELECT u.group_code AS group_code

        FROM enrollments e

        JOIN users u
            ON u.id=e.student

        WHERE e.course=?

        AND u.group_code<>''

        UNION

        SELECT r.group_code

        FROM week_roster r

        JOIN weeks w
            ON w.id=r.week

        WHERE w.course=?

        AND r.group_code<>''

        UNION

        SELECT s.group_code

        FROM sessions s

        JOIN attendance a
            ON a.session=s.id

        WHERE s.course=?

        AND s.group_code<>''

        ORDER BY group_code

    """, (
        course,
        course,
        course
    )).fetchall()

    return [
        row["group_code"]
        for row in rows
    ]

# =========================================================
# V6 — ATTENDANCE LOOKUP
# =========================================================

def lookup_attendance(
    c,
    instructor,
    course,
    week,
    student_id
):

    authorized = c.execute("""

        SELECT 1

        FROM course_instructors

        WHERE course=?

        AND instructor=?

    """, (
        course,
        instructor
    )).fetchone()

    if not authorized:

        raise ValueError(
            "Course not found or access denied."
        )

    valid_week = c.execute("""

        SELECT 1

        FROM weeks

        WHERE id=?

        AND course=?

    """, (
        week,
        course
    )).fetchone()

    if not valid_week:

        raise ValueError(
            "Weekly session not found."
        )

    row = c.execute("""

        SELECT

            u.id AS student,

            u.name,

            u.student_id,

            w.closed,

            s.id AS session,

            s.group_code AS attended_group,

            a.recorded,

            EXISTS (

                SELECT 1

                FROM attendance_revocations ar

                JOIN sessions rs
                    ON rs.id=ar.session

                WHERE rs.week=w.id

                AND ar.student=u.id

            ) AS revoked

        FROM week_roster r

        JOIN weeks w
            ON w.id=r.week

        JOIN users u
            ON u.id=r.student

        LEFT JOIN sessions s

            ON s.week=w.id

            AND s.id=(

                SELECT a2.session

                FROM attendance a2

                JOIN sessions s2
                    ON s2.id=a2.session

                WHERE s2.week=w.id

                AND a2.student=u.id

                ORDER BY a2.recorded, a2.session

                LIMIT 1

            )

        LEFT JOIN attendance a

            ON a.session=s.id

            AND a.student=u.id

        WHERE w.id=?

        AND w.course=?

        AND u.student_id=?

        AND u.role='student'

        LIMIT 1

    """, (
        week,
        course,
        student_id
    )).fetchone()

    if not row:

        return {

            "status": "Not Found",

            "message":
                "Student not found in this weekly roster."

        }

    if row["revoked"]:

        status = "Revoked"

    elif row["recorded"] is not None:

        status = "Present"

    elif row["closed"] is None:

        status = "Pending"

    else:

        status = "Absent"

    recorded = None

    if row["recorded"] is not None:

        recorded = datetime.fromtimestamp(
            row["recorded"],
            CAIRO
        ).strftime(
            "%d %b %Y | %I:%M %p"
        )

    return {

        "student": str(row["student"]),

        "student_id": row["student_id"],

        "name": row["name"],

        "session": (
            str(row["session"])
            if row["session"] is not None
            else None
        ),

        "attended_group": row["attended_group"],

        "recorded": recorded,

        "status": status

    }