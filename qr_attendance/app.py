import os
import sqlite3
import secrets
import hashlib
import hmac
import time
import io
import re
import asyncio
import logging
import json

from pathlib import Path
from datetime import datetime, timezone
from contextlib import contextmanager
from zoneinfo import ZoneInfo
from threading import BoundedSemaphore
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from PIL import Image, UnidentifiedImageError

from fastapi import FastAPI, Request
from fastapi.responses import (
    HTMLResponse,
    RedirectResponse,
    Response,
    JSONResponse
)
from fastapi.staticfiles import StaticFiles

from starlette.concurrency import run_in_threadpool

from jinja2 import (
    Environment,
    FileSystemLoader,
    select_autoescape
)

import qrcode
import cv2
import numpy as np

import weekly
import reports
import student_import

# =========================================================
# CONFIGURATION
# =========================================================

ROOT = Path(__file__).resolve().parent

DB = Path(
    os.environ.get(
        "ATTENDANCE_DB",
        ROOT / "attendance.db"
    )
)

DEV_MODE = os.environ.get("DEV") == "1"

PA_PROXY_MODE = (
    os.environ.get("DOMAIN_SOCKET", "").lower()
    == "/var/sockets/yradwan.pythonanywhere.com/app.sock"
)


PUBLIC_URL = os.environ.get(
    "PUBLIC_URL",
    "https://yradwan.pythonanywhere.com"
).rstrip("/")

parsed_public_url = urlsplit(PUBLIC_URL)

if (
    parsed_public_url.scheme != "https"
    or not parsed_public_url.hostname
    or parsed_public_url.username
    or parsed_public_url.password
    or parsed_public_url.path
    or parsed_public_url.query
    or parsed_public_url.fragment
):
    raise RuntimeError(
        "PUBLIC_URL must be a valid HTTPS origin."
    )


MAX_REQUEST_BYTES = 1_500_000
REQUEST_BODY_TIMEOUT = 10

MAX_SQLITE_INTEGER = 9223372036854775807

LOGIN_WINDOW = 900
LOGIN_ACCOUNT_LIMIT = 5
LOGIN_IP_LIMIT = 300

LOGIN_DISTRIBUTED_THRESHOLD = 20

SESSION_LIFETIME = 43200

DEVICE_COOKIE_NAME = "attendance_device"
DEVICE_COOKIE_LIFETIME = 90 * 24 * 60 * 60

DB_TIMEOUT = 5
LOGIN_DB_TIMEOUT = 10

MAX_CAMERA_BYTES = 1_000_000
MAX_CAMERA_PIXELS = 4_000_000
MAX_CAMERA_SIDE = 4096

CAMERA_QUEUE_SIZE = 8
CAMERA_MAX_QUEUE_TIME = 1.5

LOGIN_QUEUE_SIZE = 256
IMPORT_BATCH_SIZE = 25
IMPORT_QUEUE_SIZE = 1

AUDIT_MAINTENANCE_RETRY = 60

audit_maintenance_next_run = 0.0

audit_maintenance_task = None

logger = logging.getLogger(__name__)


def environment_int(name, default, minimum, maximum):

    try:
        value = int(
            os.environ.get(name, default)
        )

    except (ValueError, TypeError):
        value = default

    return max(
        minimum,
        min(maximum, value)
    )


CPU_COUNT = os.cpu_count() or 2

LOGIN_WORKERS = environment_int(
    "LOGIN_WORKERS",
    min(4, max(2, CPU_COUNT)),
    1,
    4
)

CAMERA_WORKERS = environment_int(
    "CAMERA_WORKERS",
    min(2, CPU_COUNT),
    1,
    4
)


LOGIN_POOL = ThreadPoolExecutor(
    max_workers=LOGIN_WORKERS,
    thread_name_prefix="attendance-login"
)

CAMERA_POOL = ThreadPoolExecutor(
    max_workers=CAMERA_WORKERS,
    thread_name_prefix="attendance-camera"
)


LOGIN_ADMISSION = BoundedSemaphore(
    LOGIN_WORKERS + LOGIN_QUEUE_SIZE
)

CAMERA_ADMISSION = BoundedSemaphore(
    CAMERA_WORKERS + CAMERA_QUEUE_SIZE
)

CAMERA_DECODE_LIMIT = BoundedSemaphore(
    CAMERA_WORKERS
)

IMPORT_POOL = ThreadPoolExecutor(
    max_workers=1,
    thread_name_prefix="attendance-import"
)

IMPORT_ADMISSION = BoundedSemaphore(
    1 + IMPORT_QUEUE_SIZE
)

cv2.setNumThreads(1)


class CameraBusyError(Exception):
    pass


class LoginBusyError(Exception):
    pass

class ImportBusyError(Exception):
    pass

async def bounded_work(
    pool,
    admission,
    busy_exception,
    function,
    *args
):

    if not admission.acquire(blocking=False):
        raise busy_exception()

    try:

        future = pool.submit(
            function,
            *args
        )

    except BaseException:

        admission.release()
        raise

    future.add_done_callback(
        lambda _: admission.release()
    )

    return await asyncio.wrap_future(future)


# =========================================================
# APPLICATION
# =========================================================

app = FastAPI(
    docs_url=None,
    redoc_url=None,
    openapi_url=None
)


# =========================================================
# SECURITY MIDDLEWARE
# =========================================================

class SecurityMiddleware:

    def __init__(self, app):

        self.app = app

    async def __call__(self, scope, receive, send):

        if scope["type"] != "http":

            await self.app(
                scope,
                receive,
                send
            )

            return

        request = Request(scope)

        async def secured_send(message):

            if message["type"] == "http.response.start":

                headers = [
                    (key, value)
                    for key, value
                    in message.get("headers", [])
                    if key.lower() not in {
                        b"x-frame-options",
                        b"x-content-type-options",
                        b"referrer-policy",
                        b"permissions-policy",
                        b"content-security-policy",
                        b"strict-transport-security"
                    }
                ]

                headers.extend([
                    (
                        b"x-frame-options",
                        b"DENY"
                    ),
                    (
                        b"x-content-type-options",
                        b"nosniff"
                    ),
                    (
                        b"referrer-policy",
                        b"same-origin"
                    ),
                    (
                        b"permissions-policy",
                        b"camera=(self), microphone=(), geolocation=()"
                    ),
                    (
                        b"content-security-policy",
                        (
                            b"default-src 'self'; "
                            b"script-src 'self'; "
                            b"style-src 'self' 'unsafe-inline'; "
                            b"img-src 'self' data: blob:; "
                            b"connect-src 'self'; "
                            b"media-src 'self' blob:; "
                            b"object-src 'none'; "
                            b"frame-ancestors 'none'; "
                            b"base-uri 'self'; "
                            b"form-action 'self'"
                        )
                    )
                ])

                if (
                    not DEV_MODE
                    and scope.get("scheme") == "https"
                ):

                    headers.append((
                        b"strict-transport-security",
                        b"max-age=31536000"
                    ))

                if not request.url.path.startswith("/static/"):

                    headers = [
                        (key, value)
                        for key, value in headers
                        if key.lower() != b"cache-control"
                    ]

                    headers.append((
                        b"cache-control",
                        b"no-store, no-cache, must-revalidate"
                    ))
                if (
                    request.url.path.startswith("/static/")
                    and message.get("status") in (200, 304)
                ):

                    headers = [
                        (key, value)
                        for key, value in headers
                        if key.lower() != b"cache-control"
                    ]

                    headers.append((
                        b"cache-control",
                        b"public, max-age=300, must-revalidate"
                    ))

                message["headers"] = headers

            await send(message)

        async def respond(response):

            await response(
                scope,
                receive,
                secured_send
            )

        pa_proxy_request = (
            PA_PROXY_MODE
            and scope.get("client") is None
        )

        if (
            not DEV_MODE
            and pa_proxy_request
            and request.method not in ("GET", "HEAD", "OPTIONS")
            and request.headers.get("origin") != PUBLIC_URL
        ):
            await respond(
                Response(
                    "HTTPS origin is required.",
                    status_code=403
                )
            )
            return

        if (
            not DEV_MODE
            and not pa_proxy_request
            and scope.get("scheme") != "https"
        ):

            if request.method not in ("GET", "HEAD"):

                await respond(
                    Response(
                        "HTTPS is required.",
                        status_code=403
                    )
                )

            else:

                destination = (
                    PUBLIC_URL + request.url.path
                )

                if request.url.query:

                    destination += (
                        "?" + request.url.query
                    )

                await respond(
                    RedirectResponse(
                        destination,
                        status_code=307
                    )
                )

            return

        if not request.url.path.startswith("/static/"):

            maybe_schedule_audit_maintenance()

        if (
            request.method == "POST"
                and request.url.path in (
                "/action",
                "/scan",
                "/student-lookup",
                "/attendance-lookup",
                "/student-import/preview",
                "/student-import/commit"
        )
        ):

            try:

                current = await run_in_threadpool(
                    request_identity,
                    request
                )

            except sqlite3.OperationalError:

                await respond(
                    Response(
                        "Server busy. Please try again.",
                        status_code=503,
                        headers={
                            "Retry-After": "2"
                        }
                    )
                )

                return

            if request.url.path == "/scan":

                if (
                    not current
                    or current["role"] != "student"
                ):

                    if current:

                        await run_in_threadpool(
                            safe_audit,
                            current,
                            "denied",
                            "scan"
                        )

                    await respond(
                        JSONResponse(
                            {
                                "message":
                                    "Please sign in as a student."
                            },
                            status_code=403
                        )
                    )

                    return

            elif request.url.path in (
                "/student-lookup",
                "/attendance-lookup",
                "/student-import/preview",
                "/student-import/commit"
            ):

                if (
                    not current
                    or current["role"] != "instructor"
                ):

                    await respond(
                        JSONResponse(
                            {
                                "message": "Access denied."
                            },
                            status_code=403
                        )
                    )

                    return

            elif not current:

                await respond(
                    RedirectResponse(
                        "/",
                        status_code=303
                    )
                )

                return

        if request.method in (
            "POST",
            "PUT",
            "PATCH"
        ):

            length = request.headers.get(
                "content-length"
            )

            if length is not None:

                try:

                    length = int(length)

                    if length < 0:
                        raise ValueError

                except ValueError:

                    await respond(
                        Response(
                            "Invalid request size.",
                            status_code=400
                        )
                    )

                    return

                if length > MAX_REQUEST_BYTES:

                    await respond(
                        Response(
                            "Request is too large.",
                            status_code=413
                        )
                    )

                    return

            body = bytearray()

            deadline = (
                asyncio.get_running_loop().time()
                + REQUEST_BODY_TIMEOUT
            )

            while True:

                remaining = (
                    deadline
                    - asyncio.get_running_loop().time()
                )

                try:

                    if remaining <= 0:
                        raise asyncio.TimeoutError

                    message = await asyncio.wait_for(
                        receive(),
                        timeout=remaining
                    )

                except asyncio.TimeoutError:

                    headers = {}

                    if scope.get("http_version") in (
                        "1.0",
                        "1.1"
                    ):

                        headers["Connection"] = "close"

                    await respond(
                        Response(
                            "Request body timed out.",
                            status_code=408,
                            headers=headers
                        )
                    )

                    return

                if message["type"] == "http.disconnect":
                    return

                if message["type"] != "http.request":
                    continue

                chunk = message.get(
                    "body",
                    b""
                )

                if (
                    len(body) + len(chunk)
                    > MAX_REQUEST_BYTES
                ):

                    await respond(
                        Response(
                            "Request is too large.",
                            status_code=413
                        )
                    )

                    return

                body.extend(chunk)

                if not message.get(
                    "more_body",
                    False
                ):

                    break

            body_bytes = bytes(body)

            body.clear()

            received = False

            async def limited_receive():

                nonlocal received

                if received:
                    return await receive()

                received = True

                return {
                    "type": "http.request",
                    "body": body_bytes,
                    "more_body": False
                }

            await self.app(
                scope,
                limited_receive,
                secured_send
            )

            return

        await self.app(
            scope,
            receive,
            secured_send
        )


app.add_middleware(SecurityMiddleware)

app.mount(
    "/static",
    StaticFiles(
        directory=ROOT / "static"
    ),
    name="static"
)


# =========================================================
# TEMPLATE CONFIGURATION
# =========================================================

env = Environment(
    loader=FileSystemLoader(
        ROOT / "templates"
    ),
    autoescape=select_autoescape(["html"])
)


def stamp(t):

    if t is None:
        return "—"

    return datetime.fromtimestamp(
        t,
        ZoneInfo("Africa/Cairo")
    ).strftime(
        "%d %b %Y | %I:%M %p"
    )


env.filters["stamp"] = stamp


# =========================================================
# DATABASE
# =========================================================

@contextmanager
def db(timeout=DB_TIMEOUT):

    c = sqlite3.connect(
        DB,
        timeout=timeout
    )

    c.row_factory = sqlite3.Row

    try:

        c.execute(
            "PRAGMA foreign_keys=ON"
        )

        c.execute(
            f"PRAGMA busy_timeout={int(timeout * 1000)}"
        )

        c.execute(
            "PRAGMA cache_size=-2048"
        )

        c.execute(
            "PRAGMA temp_store=FILE"
        )

        yield c

        c.commit()

    except Exception:

        c.rollback()

        raise

    finally:

        c.close()

# =========================================================
# AUTOMATIC DATABASE MAINTENANCE
# =========================================================

def run_audit_maintenance():

    with db(timeout=2) as c:

        c.execute(
            "BEGIN IMMEDIATE"
        )

        return weekly.cleanup_audit_log(c)


async def audit_maintenance_worker():

    global audit_maintenance_next_run

    try:

        completed = await run_in_threadpool(
            run_audit_maintenance
        )

        if completed:

            audit_maintenance_next_run = (

                time.monotonic()

                + weekly.AUDIT_CLEANUP_INTERVAL

            )

        else:

            # More old records remain.
            # Wait before processing another batch.

            audit_maintenance_next_run = (

                time.monotonic()

                + AUDIT_MAINTENANCE_RETRY

            )

    except Exception:

        logger.warning(
            "Automatic audit maintenance failed.",
            exc_info=True
        )

        audit_maintenance_next_run = (

            time.monotonic()

            + AUDIT_MAINTENANCE_RETRY

        )


def maybe_schedule_audit_maintenance():

    global audit_maintenance_task

    if (
        time.monotonic()
        < audit_maintenance_next_run
    ):

        return

    if (

        audit_maintenance_task is not None

        and not audit_maintenance_task.done()

    ):

        return

    audit_maintenance_task = asyncio.create_task(

        audit_maintenance_worker()

    )

# =========================================================
# PASSWORD SECURITY
# =========================================================

def password(p, s=None):

    s = s or secrets.token_hex(16)

    hashed = hashlib.pbkdf2_hmac(
        "sha256",
        p.encode(),
        bytes.fromhex(s),
        600000
    ).hex()

    return s + "$" + hashed


def verify(p, v):

    try:

        return hmac.compare_digest(
            password(
                p,
                v.split("$")[0]
            ),
            v
        )

    except (
        ValueError,
        TypeError,
        AttributeError
    ):

        return False


def digest(t):

    return hashlib.sha256(
        t.encode()
    ).hexdigest()


def secure_compare(first, second):

    try:

        return hmac.compare_digest(
            str(first).encode("utf-8"),
            str(second).encode("utf-8")
        )

    except (
        TypeError,
        ValueError
    ):

        return False


# =========================================================
# DATABASE INITIALIZATION
# =========================================================

def init():

    with db(timeout=10) as c:

        c.executescript("""

            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                student_id TEXT UNIQUE COLLATE NOCASE,
                role TEXT NOT NULL CHECK(
                    role IN (
                        'admin',
                        'instructor',
                        'student'
                    )
                ),
                password TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS courses(
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                instructor INTEGER NOT NULL
                    REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS enrollments(
                course INTEGER REFERENCES courses(id),
                student INTEGER REFERENCES users(id),
                PRIMARY KEY(course,student)
            );

            CREATE TABLE IF NOT EXISTS sessions(
                id INTEGER PRIMARY KEY,
                course INTEGER NOT NULL
                    REFERENCES courses(id),
                created INTEGER NOT NULL,
                expires INTEGER NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                token TEXT NOT NULL UNIQUE
            );

            CREATE TABLE IF NOT EXISTS attendance(
                session INTEGER REFERENCES sessions(id),
                student INTEGER REFERENCES users(id),
                recorded INTEGER NOT NULL,
                PRIMARY KEY(session,student)
            );

            CREATE TABLE IF NOT EXISTS corrections(
                id INTEGER PRIMARY KEY,
                session INTEGER REFERENCES sessions(id),
                student INTEGER REFERENCES users(id),
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created INTEGER NOT NULL,
                decided INTEGER,
                reviewer INTEGER REFERENCES users(id),
                decision_note TEXT,
                UNIQUE(session,student)
            );

            CREATE TABLE IF NOT EXISTS logins(
                token TEXT PRIMARY KEY,
                user_id INTEGER REFERENCES users(id),
                expires INTEGER NOT NULL,
                csrf TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS login_attempts(
                id INTEGER PRIMARY KEY,
                attempt_key TEXT NOT NULL,
                created INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS
            idx_login_attempts_key_time
            ON login_attempts(
                attempt_key,
                created
            );

            CREATE INDEX IF NOT EXISTS
            idx_login_attempts_created
            ON login_attempts(created);

            CREATE INDEX IF NOT EXISTS
            idx_logins_expires
            ON logins(expires);

            CREATE INDEX IF NOT EXISTS
            idx_logins_user
            ON logins(user_id);

        """)

        c.execute(
            "BEGIN IMMEDIATE"
        )

        weekly.migrate(c)

        weekly.install_attendance_guards(c)

        weekly.install_audit_log(c)

        c.execute("""
            CREATE TABLE IF NOT EXISTS attendance_devices(
                session INTEGER NOT NULL,
                student INTEGER NOT NULL,
                browser_hash TEXT NOT NULL,
                device_hash TEXT,
                PRIMARY KEY(session, student),
                FOREIGN KEY(session, student)
                    REFERENCES attendance(session, student)
                    ON DELETE CASCADE
            )
        """)

        c.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_attendance_devices_browser
            ON attendance_devices(browser_hash)
        """)

        c.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_attendance_devices_signal
            ON attendance_devices(device_hash)
        """)

        admin = c.execute("""

            SELECT 1
            FROM users
            WHERE role='admin'

        """).fetchone()

        if not admin:

            p = os.environ.get(
                "ADMIN_PASSWORD"
            )

            if not p:

                raise RuntimeError(
                    "ADMIN_PASSWORD must be configured "
                    "when creating the first administrator."
                )

            if not 10 <= len(p) <= 128:

                raise ValueError(
                    "ADMIN_PASSWORD must contain "
                    "10–128 characters."
                )

            c.execute("""

                INSERT INTO users(
                    name,
                    email,
                    role,
                    password
                )

                VALUES(?,?,?,?)

            """, (
                "Administrator",
                "admin@example.com",
                "admin",
                password(p)
            ))


init()


# =========================================================
# AUTHENTICATION HELPERS
# =========================================================

def user(c, r):

    t = r.cookies.get(
        "sid",
        ""
    )

    if not t or len(t) > 512:
        return None

    return c.execute("""

        SELECT u.*, l.csrf

        FROM logins l

        JOIN users u
            ON u.id=l.user_id

        WHERE l.token=?
        AND l.expires>?

    """, (
        digest(t),
        int(time.time())
    )).fetchone()


def request_identity(r):

    with db() as c:

        current = user(c, r)

        if not current:
            return None

        return {
            "id": current["id"],
            "role": current["role"]
        }


# =========================================================
# VALIDATION
# =========================================================

def require(condition, message):

    if not condition:
        raise ValueError(message)


def field(f, key, limit=200):

    value = str(
        f.get(key, "")
    ).strip()

    require(
        0 < len(value) <= limit,
        f"Invalid {key}."
    )

    require(
        not re.search(
            r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]",
            value
        ),
        f"Invalid characters in {key}."
    )

    if key in (
        "name",
        "email",
        "student_id",
        "code"
    ):

        require(
            not re.search(
                r"[\r\n\t]",
                value
            ),
            f"Invalid characters in {key}."
        )

    if key == "student_id":

        require(
            "@" not in value,
            "Student ID must not contain @."
        )

    return value


def number(f, key):

    try:

        value = int(
            f.get(key, "")
        )

    except (
        ValueError,
        TypeError,
        OverflowError
    ):

        raise ValueError(
            f"Invalid {key}."
        ) from None

    require(
        1 <= value <= MAX_SQLITE_INTEGER,
        f"Invalid {key}."
    )

    return value


def valid_database_id(value):

    return (
        isinstance(value, int)
        and 1 <= value <= MAX_SQLITE_INTEGER
    )


def valid_email(email):

    return re.fullmatch(
        r"[^\s@]+@[^\s@]+\.[^\s@]+",
        email
    )


# =========================================================
# ACTIVITY LOG
# =========================================================

def audit_actor(account=None):

    if account:

        return {
            "id": account["id"],
            "role": account["role"]
        }

    return {
        "id": None,
        "role": "anonymous"
    }


def safe_audit(actor, action, target=""):

    normalized_target = str(
        target
    )[:250]

    for attempt in range(3):

        try:

            with db(timeout=2) as c:

                weekly.record_audit(
                    c,
                    audit_actor(actor),
                    action,
                    normalized_target
                )

            return True

        except sqlite3.OperationalError as e:

            if (
                "locked" not in str(e).lower()
                and "busy" not in str(e).lower()
            ):

                break

            if attempt < 2:

                time.sleep(
                    0.05 * (attempt + 1)
                )

        except Exception:

            break

    logger.warning(
        "Unable to write activity log event: %s",
        action
    )

    return False


# =========================================================
# RENDERING
# =========================================================

def render(r, **kw):

    return HTMLResponse(
        env.get_template(
            "index.html"
        ).render(**kw),
        headers={
            "Cache-Control":
                "no-store, no-cache, must-revalidate"
        }
    )


# =========================================================
# USER MANAGEMENT
# =========================================================

def add_user(c, f, role):

    name = field(
        f,
        "name",
        100
    )

    email = field(
        f,
        "email",
        150
    ).lower()

    p = str(
        f.get("password", "")
    )

    sid = (
        field(
            f,
            "student_id",
            60
        )
        if role == "student"
        else None
    )

    require(
        valid_email(email),
        "Invalid email."
    )

    require(
        10 <= len(p) <= 128,
        "Password must contain 10–128 characters."
    )

    group = (
        weekly.group_code(
            f.get("group")
        )
        if role == "student"
        else ""
    )

    cursor = c.execute("""

        INSERT INTO users(
            name,
            email,
            student_id,
            role,
            password,
            group_code
        )

        VALUES(?,?,?,?,?,?)

    """, (
        name,
        email,
        sid,
        role,
        password(p),
        group
    ))

    return cursor.lastrowid


# =========================================================
# COURSE AUTHORIZATION
# =========================================================

def find_enrollment_student(c, key):

    return c.execute("""
        SELECT id, name, student_id, group_code
        FROM users
        WHERE role = 'student'
        AND (
            student_id = ?
            OR email = ?
        )
    """, (key, key)).fetchone()


def validate_new_student(student_id, name, group):

    student_id = field(
        {"student_id": student_id},
        "student_id",
        60
    )

    require(
        re.fullmatch(
            r"[A-Za-z0-9_-]{6,60}",
            student_id
        ),
        "Invalid student ID."
    )

    name = field(
        {"name": name},
        "name",
        100
    )

    group = weekly.group_code(group)

    return student_id, name, group


def prepare_new_student(student_id, name, group):

    student_id, name, group = validate_new_student(
        student_id,
        name,
        group
    )

    return {
        "student_id": student_id,
        "name": name,
        "group": group,
        "email": (
            "student-"
            + digest(student_id.casefold())
            + "@accounts.invalid"
        ),
        "password_hash": password(
            student_id + "@Sis"
        )
    }


def create_enrollment_student(c, prepared):

    existing = find_enrollment_student(
        c,
        prepared["student_id"]
    )

    if existing:
        return existing, False

    cursor = c.execute("""
        INSERT INTO users(
            name,
            email,
            student_id,
            role,
            password,
            group_code
        )
        VALUES(?,?,?,'student',?,?)
    """, (
        prepared["name"],
        prepared["email"],
        prepared["student_id"],
        prepared["password_hash"],
        prepared["group"]
    ))

    student = c.execute("""
        SELECT id, name, student_id, group_code
        FROM users
        WHERE id = ?
    """, (
        cursor.lastrowid,
    )).fetchone()

    return student, True


def enroll_student_in_course(c, course, student):

    cursor = c.execute("""
        INSERT INTO enrollments(
            course,
            student,
            group_code
        )
        VALUES(?,?,?)
        ON CONFLICT(course, student) DO NOTHING
    """, (
        course,
        student["id"],
        student["group_code"]
    ))

    if cursor.rowcount != 1:
        return False

    c.execute("""
        INSERT OR IGNORE INTO week_roster
        SELECT id, ?, ?
        FROM weeks
        WHERE course = ?
        AND closed IS NULL
    """, (
        student["id"],
        student["group_code"],
        course
    ))

    return True

def own(c, u, course):

    require(
        valid_database_id(course),
        "Invalid course."
    )

    require(

        c.execute("""

            SELECT 1

            FROM course_instructors

            WHERE course=?
            AND instructor=?

        """, (
            course,
            u["id"]
        )).fetchone(),

        "Course not found or access denied."
    )


# =========================================================
# CAMERA DECODING
# =========================================================

def _decode_camera_frame(raw):

    if (
        not raw
        or len(raw) > MAX_CAMERA_BYTES
    ):

        raise ValueError(
            "Invalid camera frame."
        )

    try:

        with Image.open(
            io.BytesIO(raw)
        ) as image:

            if image.format not in (
                "JPEG",
                "PNG"
            ):

                raise ValueError(
                    "Unsupported camera format."
                )

            width, height = image.size

            if (
                width < 1
                or height < 1
                or width > MAX_CAMERA_SIDE
                or height > MAX_CAMERA_SIDE
                or width * height > MAX_CAMERA_PIXELS
            ):

                raise ValueError(
                    "Camera frame is too large."
                )

            image.thumbnail((
                1280,
                1280
            ))

            image = image.convert("L")

            frame = np.array(
                image,
                dtype=np.uint8
            )

        detector = cv2.QRCodeDetector()

        token, _, _ = detector.detectAndDecode(
            frame
        )

        return (
            token.strip()
            if token
            else ""
        )

    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        OSError,
        cv2.error
    ):

        raise ValueError(
            "Invalid camera frame."
        ) from None


def decode_camera_frame(raw):

    acquired = CAMERA_DECODE_LIMIT.acquire(
        blocking=False
    )

    if not acquired:

        raise CameraBusyError(
            "Server busy. Retrying..."
        )

    try:

        return _decode_camera_frame(raw)

    finally:

        CAMERA_DECODE_LIMIT.release()


def queued_camera_decode(raw, queued_at):

    if (
        time.monotonic() - queued_at
        > CAMERA_MAX_QUEUE_TIME
    ):

        raise CameraBusyError(
            "Camera frame expired in queue."
        )

    return decode_camera_frame(raw)


async def decode_camera_async(raw):

    if (
        not raw
        or len(raw) > MAX_CAMERA_BYTES
    ):

        raise ValueError(
            "Invalid camera frame."
        )

    return await bounded_work(
        CAMERA_POOL,
        CAMERA_ADMISSION,
        CameraBusyError,
        queued_camera_decode,
        raw,
        time.monotonic()
    )


# =========================================================
# ATTENDANCE
# =========================================================

def browser_device_id(r):

    value = r.cookies.get(
        DEVICE_COOKIE_NAME,
        ""
    )

    if re.fullmatch(
        r"[a-f0-9]{64}",
        value
    ):

        return value

    return secrets.token_hex(32)


def set_device_cookie(response, device_id):

    response.set_cookie(
        key=DEVICE_COOKIE_NAME,
        value=device_id,
        max_age=DEVICE_COOKIE_LIFETIME,
        httponly=True,
        secure=not DEV_MODE,
        samesite="strict",
        path="/"
    )

    return response


def normalize_device_signal(value):

    value = str(
        value or ""
    ).strip().lower()

    if re.fullmatch(
        r"[a-f0-9]{64}",
        value
    ):

        return value

    return None


def scoped_device_hash(week, kind, value):

    if not value:
        return None

    return digest(
        f"attendance-v5:{week}:{kind}:{value}"
    )


def record_attendance_device(
    c,
    session,
    student,
    week,
    browser_id,
    device_signal
):

    if not browser_id:
        return

    browser_hash = scoped_device_hash(
        week,
        "browser",
        browser_id
    )

    device_hash = scoped_device_hash(
        week,
        "device",
        normalize_device_signal(device_signal)
    )

    c.execute("""
        INSERT INTO attendance_devices(
            session,
            student,
            browser_hash,
            device_hash
        )
        VALUES(?,?,?,?)
    """, (
        session,
        student,
        browser_hash,
        device_hash
    ))

def checkin(
    c,
    u,
    token,
    browser_id=None,
    device_signal=None
):

    require(
        u["role"] == "student",
        "Only students can check in."
    )

    now = int(time.time())

    s = weekly.resolve(
        c,
        token,
        now
    )

    e = c.execute("""

        SELECT group_code

        FROM week_roster

        WHERE week=?
        AND student=?

    """, (
        s["week"],
        u["id"]
    )).fetchone()

    require(
        e,
        "You are not enrolled in this course."
    )

    if (
        s["week_restrict_group"]
        or s["restrict_group"]
    ):

        require(
            e["group_code"] == s["group_code"],
            "Attendance is restricted to this group."
        )

    revoked = c.execute("""

        SELECT 1

        FROM attendance_revocations ar

        JOIN sessions rs
            ON rs.id=ar.session

        WHERE rs.week=?

        AND ar.student=?

        LIMIT 1

    """, (
        s["week"],
        u["id"]
    )).fetchone()

    require(
        not revoked,
        "Your attendance for this week "
        "has been revoked by the instructor."
    )

    existing = c.execute("""

        SELECT 1

        FROM attendance a

        JOIN sessions x
            ON x.id=a.session

        WHERE x.week=?
        AND a.student=?

    """, (
        s["week"],
        u["id"]
    )).fetchone()

    require(
        not existing,
        "Attendance already recorded."
    )

    c.execute("""

        INSERT INTO attendance

        VALUES(?,?,?)

    """, (
        s["id"],
        u["id"],
        now
    ))
    record_attendance_device(
        c,
        session=s["id"],
        student=u["id"],
        week=s["week"],
        browser_id=browser_id,
        device_signal=device_signal
    )


# =========================================================
# DASHBOARD
# =========================================================

def dashboard(
    c,
    r,
    u,
    msg="",
    error=False
):

    uid = u["id"]
    role = u["role"]

    data = {}

    if role == "admin":

        data.update(
            weekly.admin_users_page(
                c,
                r.query_params
            )
        )

        data.update(
            weekly.audit_page(
                c,
                r.query_params
            )
        )

    if role == "instructor":

        data["courses"] = c.execute("""

            SELECT co.*

            FROM courses co

            JOIN course_instructors ci
                ON ci.course=co.id

            WHERE ci.instructor=?

            ORDER BY co.name

        """, (
            uid,
        )).fetchall()

        data["session_groups"] = {
            co["id"]: weekly.available_session_groups(
                c,
                co["id"]
            )
            for co in data["courses"]
        }

        data["report_groups"] = {
            co["id"]: weekly.available_report_groups(
                c,
                co["id"]
            )
            for co in data["courses"]
        }

        data["teachers"] = c.execute("""

            SELECT id,name,email

            FROM users

            WHERE role='instructor'
            AND id<>?

            ORDER BY name

        """, (
            uid,
        )).fetchall()

        data["members"] = c.execute("""

            SELECT ci.course,u.id,u.name

            FROM course_instructors ci

            JOIN users u
                ON u.id=ci.instructor

            JOIN course_instructors own_ci
                ON own_ci.course=ci.course

            WHERE own_ci.instructor=?

            ORDER BY u.name

        """, (
            uid,
        )).fetchall()

        data.update(

            weekly.instructor_rosters(

                c,

                uid,

                data["courses"],

                r.query_params

            )

        )

        data["roster_query"] = {}

        for course_id, state in data[
            "roster_pagination"
        ].items():

            if state["search"]:

                data["roster_query"][
                    f"roster_search_{course_id}"
                ] = state["search"]

            if state["group"]:

                data["roster_query"][
                    f"roster_group_{course_id}"
                ] = state["group"]

            if state["page"] > 1:

                data["roster_query"][
                    f"roster_page_{course_id}"
                ] = state["page"]

        data["weeks"] = c.execute("""

            SELECT w.*,co.code

            FROM weeks w

            JOIN courses co
                ON co.id=w.course

            JOIN course_instructors ci
                ON ci.course=w.course

            WHERE ci.instructor=?

            ORDER BY w.number DESC

        """, (
            uid,
        )).fetchall()

        data["sessions"] = c.execute("""

            SELECT
                s.*,
                co.code,
                w.number,
                w.closed,
                w.restrict_group
                    AS week_restrict_group

            FROM sessions s

            JOIN courses co
                ON co.id=s.course

            JOIN weeks w
                ON w.id=s.week

            JOIN course_instructors ci
                ON ci.course=s.course

            WHERE ci.instructor=?

            ORDER BY s.id DESC

        """, (
            uid,
        )).fetchall()

        data["corrections"] = c.execute("""

            SELECT
                cr.*,
                u.name,
                co.code,
                w.number

            FROM corrections cr

            JOIN users u
                ON u.id=cr.student

            JOIN sessions s
                ON s.id=cr.session

            JOIN weeks w
                ON w.id=s.week

            JOIN courses co
                ON co.id=w.course

            JOIN course_instructors ci
                ON ci.course=co.id

            WHERE ci.instructor=?

            ORDER BY cr.id DESC

        """, (
            uid,
        )).fetchall()

    if role == "student":

        data["history"] = weekly.history(
            c,
            uid
        )

        data["courses"] = c.execute("""

            SELECT co.*,u.group_code

            FROM courses co

            JOIN enrollments e
                ON e.course=co.id

            JOIN users u
                ON u.id=e.student

            WHERE e.student=?

            ORDER BY co.name

        """, (
            uid,
        )).fetchall()

    return render(
        r,
        u=u,
        msg=msg,
        error=error,
        now=int(time.time()),
        **data
    )


# =========================================================
# HOME
# =========================================================

@app.get(
    "/",
    response_class=HTMLResponse
)

def home(r: Request):

    with db() as c:

        u = user(c, r)

        if u:

            response = dashboard(
                c,
                r,
                u
            )

            if u["role"] == "student":

                response = set_device_cookie(
                    response,
                    browser_device_id(r)
                )

            return response

        return render(
            r,
            u=None
        )


@app.get(
    "/favicon.ico",
    include_in_schema=False
)
def favicon():

    return Response(
        status_code=204
    )


# =========================================================
# LOGIN SECURITY
# =========================================================

DUMMY_PASSWORD_HASH = password(
    "unused-dummy-password",
    "0" * 32
)


def find_login_account(c, identifier):

    return c.execute("""

        SELECT *

        FROM users

        WHERE email=?
        OR student_id=?

    """, (
        identifier,
        identifier
    )).fetchone()


def login_identity(account, identifier):

    if account:

        return (
            "user:"
            + str(account["id"])
        )

    return (
        "unknown:"
        + digest(identifier.lower())
    )


def login_keys(account, identifier, ip_hash):

    identity = login_identity(
        account,
        identifier
    )

    return (
        "pair:" + digest(
            identity + ":" + ip_hash
        ),
        "ip:" + ip_hash,
        "account:" + digest(identity)
    )


def count_login_attempts(c, key, now):

    return c.execute("""

        SELECT COUNT(*)

        FROM login_attempts

        WHERE attempt_key=?
        AND created>?

    """, (
        key,
        now - LOGIN_WINDOW
    )).fetchone()[0]


def login_is_limited(
    c,
    pair_key,
    ip_key,
    now
):

    return (
        count_login_attempts(
            c,
            pair_key,
            now
        ) >= LOGIN_ACCOUNT_LIMIT

        or

        count_login_attempts(
            c,
            ip_key,
            now
        ) >= LOGIN_IP_LIMIT
    )


def login_limit_response(r):

    return render(
        r,
        u=None,
        msg=(
            "Too many login attempts. "
            "Please try again later."
        ),
        error=True
    )


def invalid_login_response(r):

    return render(
        r,
        u=None,
        msg="Invalid credentials.",
        error=True
    )


def process_login(
    r,
    identifier,
    supplied_password
):

    now = int(time.time())

    client_ip = (
        r.client.host
        if r.client
        else "unknown"
    )

    ip_hash = digest(client_ip)

    # Read the account without holding a write lock.

    with db(
        timeout=LOGIN_DB_TIMEOUT
    ) as c:

        account = find_login_account(
            c,
            identifier
        )

        pair_key, ip_key, global_key = login_keys(
            account,
            identifier,
            ip_hash
        )

        if login_is_limited(
            c,
            pair_key,
            ip_key,
            now
        ):

            return login_limit_response(r)

        global_attempts = count_login_attempts(
            c,
            global_key,
            now
        )

    # Soft mitigation for distributed login guessing.
    # Does not permanently lock an account.

    if global_attempts >= LOGIN_DISTRIBUTED_THRESHOLD:

        delay = min(
            1.0,
            0.25 + (
                global_attempts
                - LOGIN_DISTRIBUTED_THRESHOLD
            ) * 0.025
        )

        time.sleep(delay)

    stored_hash = (
        account["password"]
        if account
        else DUMMY_PASSWORD_HASH
    )

    # Expensive password verification is outside
    # the database write transaction.

    valid = verify(
        supplied_password,
        stored_hash
    )

    with db(
        timeout=LOGIN_DB_TIMEOUT
    ) as c:

        c.execute(
            "BEGIN IMMEDIATE"
        )

        now = int(time.time())

        current = find_login_account(
            c,
            identifier
        )

        pair_key, ip_key, global_key = login_keys(
            current,
            identifier,
            ip_hash
        )

        c.execute("""

            DELETE FROM login_attempts

            WHERE created<=?

        """, (
            now - LOGIN_WINDOW,
        ))

        pair_attempts = count_login_attempts(
            c,
            pair_key,
            now
        )

        ip_attempts = count_login_attempts(
            c,
            ip_key,
            now
        )

        if (
            pair_attempts >= LOGIN_ACCOUNT_LIMIT
            or ip_attempts >= LOGIN_IP_LIMIT
        ):

            return login_limit_response(r)

        account_unchanged = (
            account is not None
            and current is not None
            and account["id"] == current["id"]
            and secure_compare(
                stored_hash,
                current["password"]
            )
        )

        if not valid or not account_unchanged:

            c.executemany("""

                INSERT INTO login_attempts(
                    attempt_key,
                    created
                )

                VALUES(?,?)

            """, (
                (pair_key, now),
                (ip_key, now),
                (global_key, now)
            ))

            target = (
                str(current["id"])
                if current
                else "Unknown account"
            )

            weekly.record_audit(
                c,
                audit_actor(current),
                "login_failed",
                target
            )

            if (
                pair_attempts + 1 == LOGIN_ACCOUNT_LIMIT
                or ip_attempts + 1 == LOGIN_IP_LIMIT
            ):

                weekly.record_audit(
                    c,
                    audit_actor(current),
                    "account_locked",
                    target
                )

            c.commit()

            return invalid_login_response(r)

        # Successful login: only one write transaction.

        c.execute("""

            DELETE FROM login_attempts

            WHERE attempt_key=?

        """, (
            pair_key,
        ))

        c.execute("""

            DELETE FROM logins

            WHERE expires<=?

        """, (
            now,
        ))

        token = secrets.token_urlsafe(32)

        csrf = secrets.token_urlsafe(32)

        c.execute("""

            INSERT INTO logins(
                token,
                user_id,
                expires,
                csrf
            )

            VALUES(?,?,?,?)

        """, (
            digest(token),
            current["id"],
            now + SESSION_LIFETIME,
            csrf
        ))

        weekly.record_audit(
            c,
            current,
            "login_success",
            str(current["id"])
        )

    response = RedirectResponse(
        "/",
        status_code=303
    )

    response.set_cookie(
        key="sid",
        value=token,
        httponly=True,
        secure=not DEV_MODE,
        samesite="strict",
        max_age=SESSION_LIFETIME,
        path="/"
    )

    return response


@app.post("/auth")
async def auth(r: Request):

    try:

        async with r.form(
            max_files=0,
            max_fields=8,
            max_part_size=4096
        ) as f:

            if f.get("action") == "register":

                return render(
                    r,
                    u=None,
                    msg=(
                        "Accounts are created "
                        "by administrators only."
                    ),
                    error=True
                )

            identifier = str(
                f.get("email", "")
            ).strip()

            supplied_password = str(
                f.get("password", "")
            )

            if (
                not identifier
                or len(identifier) > 150
                or not supplied_password
                or len(supplied_password) > 128
            ):

                return invalid_login_response(r)

        return await bounded_work(
            LOGIN_POOL,
            LOGIN_ADMISSION,
            LoginBusyError,
            process_login,
            r,
            identifier,
            supplied_password
        )

    except (
        LoginBusyError,
        sqlite3.OperationalError
    ):

        return render(
            r,
            u=None,
            msg=(
                "Server busy. Please try again."
            ),
            error=True
        )

    except sqlite3.IntegrityError:

        return render(
            r,
            u=None,
            msg=(
                "Unable to sign in. Please try again."
            ),
            error=True
        )


# =========================================================
# ACTION ENDPOINT
# =========================================================

@app.post("/action")
async def action(r: Request):

    try:

        current_user = await run_in_threadpool(
            request_identity,
            r
        )

        if not current_user:

            return RedirectResponse(
                "/",
                303
            )

        async with r.form(
            max_files=0,
            max_fields=1000,
            max_part_size=8192
        ) as f:

            return await run_in_threadpool(
                process_action,
                r,
                f
            )

    except sqlite3.OperationalError:

        return Response(
            "Server busy. Please try again.",
            status_code=503,
            headers={
                "Retry-After": "2"
            }
        )

@app.post("/student-lookup")
async def student_lookup(r: Request):

    try:

        async with r.form(
            max_files=0,
            max_fields=5,
            max_part_size=4096
        ) as form:

            course = number(form, "course")

            key = field(
                form,
                "student",
                150
            )

            csrf = str(form.get("csrf", ""))

        def lookup():

            with db() as c:

                u = user(c, r)

                require(
                    u and u["role"] == "instructor",
                    "Access denied."
                )

                require(
                    secure_compare(csrf, u["csrf"]),
                    "Invalid request."
                )

                own(c, u, course)

                st = find_enrollment_student(c, key)

                if not st:

                    return {"exists": False}

                enrolled = c.execute("""
                    SELECT 1
                    FROM enrollments
                    WHERE course = ?
                    AND student = ?
                """, (
                    course,
                    st["id"]
                )).fetchone()

                return {
                    "exists": True,
                    "name": st["name"],
                    "student_id": st["student_id"],
                    "group": st["group_code"],
                    "enrolled": bool(enrolled)
                }

        result = await run_in_threadpool(lookup)

        return JSONResponse(result)

    except ValueError as e:

        message = str(e)

        return JSONResponse(
            {"message": message},
            status_code=(
                403 if message in (
                    "Access denied.",
                    "Invalid request.",
                    "Course not found or access denied."
                ) else 400
            )
        )

    except sqlite3.OperationalError:

        return JSONResponse(
            {"message": "Server busy. Try again."},
            status_code=503,
            headers={"Retry-After": "2"}
        )



# =========================================================
# V6 — ATTENDANCE LOOKUP
# =========================================================

@app.post("/attendance-lookup")
async def attendance_lookup(r: Request):

    try:

        async with r.form(
            max_files=0,
            max_fields=5,
            max_part_size=4096
        ) as form:

            course = number(form, "course")

            week = number(form, "week")

            student_id = field(
                form,
                "student_id",
                60
            )

            csrf = str(
                form.get("csrf", "")
            )

        def lookup():

            with db() as c:

                u = user(c, r)

                require(
                    u and u["role"] == "instructor",
                    "Access denied."
                )

                require(
                    secure_compare(csrf, u["csrf"]),
                    "Invalid request."
                )

                own(c, u, course)

                return weekly.lookup_attendance(
                    c,
                    u["id"],
                    course,
                    week,
                    student_id
                )

        result = await run_in_threadpool(lookup)

        return JSONResponse(result)

    except ValueError as e:

        message = str(e)

        return JSONResponse(
            {"message": message},
            status_code=(
                403 if message in (
                    "Access denied.",
                    "Invalid request.",
                    "Course not found or access denied."
                ) else 400
            )
        )

    except sqlite3.OperationalError:

        return JSONResponse(
            {
                "message":
                    "Server busy. Try again."
            },
            status_code=503,
            headers={"Retry-After": "2"}
        )

# =========================================================
# BULK STUDENT IMPORT
# =========================================================

def authorize_student_import(c, r, course, csrf):

    u = user(c, r)

    require(
        u and u["role"] == "instructor",
        "Access denied."
    )

    require(
        secure_compare(csrf, u["csrf"]),
        "Invalid request."
    )

    own(c, u, course)

    return u


def import_error_response(error):

    message = str(error)

    status = 400

    if message in (
        "Access denied.",
        "Invalid request.",
        "Course not found or access denied."
    ):

        status = 403

    return JSONResponse(
        {"message": message},
        status_code=status
    )


def import_busy_response():

    return JSONResponse(
        {
            "message": (
                "Import is busy. Please try again."
            )
        },
        status_code=503,
        headers={
            "Retry-After": "2"
        }
    )


def parse_import_json(value):

    try:

        return json.loads(value)

    except (
        ValueError,
        TypeError,
        RecursionError
    ):

        raise ValueError(
            "Invalid import data."
        ) from None


def student_import_preview(
    r,
    course,
    csrf,
    raw,
    sheet_name,
    mapping,
    has_header
):

    with db() as c:

        authorize_student_import(
            c,
            r,
            course,
            csrf
        )

    result = student_import.preview_students(
        raw,
        sheet_name=sheet_name,
        mapping=mapping,
        has_header=has_header
    )

    if result["status"] != "ready":

        return result

    summary = {

        "new_accounts": 0,

        "existing_accounts": 0,

        "already_enrolled": 0,

        "conflicts": 0,

        "blocked": 0,

        "importable": 0
    }

    with db() as c:

        authorize_student_import(
            c,
            r,
            course,
            csrf
        )

        for row in result["students"]:

            student_id = row["student_id"]

            st = find_enrollment_student(
                c,
                student_id
            )

            row["warnings"] = []

            row["importable"] = True

            if not st:

                try:

                    validate_new_student(
                        student_id,
                        row["name"],
                        row["group"]
                    )

                except ValueError as e:

                    row["status"] = "invalid"

                    row["warnings"].append(
                        str(e)
                    )

                    row["importable"] = False

                    summary["blocked"] += 1

                    continue

                conflict = c.execute("""
                    SELECT 1
                    FROM users
                    WHERE student_id = ?
                    OR email = ?
                """, (
                    student_id,
                    (
                        "student-"
                        + digest(
                            student_id.casefold()
                        )
                        + "@accounts.invalid"
                    )
                )).fetchone()

                if conflict:

                    row["status"] = "invalid"

                    row["warnings"].append(
                        "Account identifier conflict."
                    )

                    row["importable"] = False

                    summary["blocked"] += 1

                    continue

                row["status"] = "new_account"

                summary["new_accounts"] += 1

                summary["importable"] += 1

                continue

            row["existing_name"] = st["name"]

            row["existing_group"] = st["group_code"]

            if (
                st["name"].strip().casefold()
                != row["name"].strip().casefold()
            ):

                row["warnings"].append(
                    "Existing account has a different name."
                )

            if (
                st["group_code"]
                != row["group"]
            ):

                row["warnings"].append(
                    "Existing account has a different group."
                )

            if row["warnings"]:

                summary["conflicts"] += 1

            enrolled = c.execute("""
                SELECT 1
                FROM enrollments
                WHERE course = ?
                AND student = ?
            """, (
                course,
                st["id"]
            )).fetchone()

            if enrolled:

                row["status"] = "already_enrolled"

                row["importable"] = False

                summary["already_enrolled"] += 1

            else:

                row["status"] = "existing_account"

                summary["existing_accounts"] += 1

                summary["importable"] += 1

    result["summary"].update(summary)

    return result


@app.post("/student-import/preview")
async def preview_student_import(r: Request):

    try:

        async with r.form(
            max_files=1,
            max_fields=8,
            max_part_size=8192
        ) as f:

            course = number(f, "course")

            csrf = str(
                f.get("csrf", "")
            )

            sheet_name = str(
                f.get("sheet", "")
            ).strip() or None

            require(
                sheet_name is None
                or len(sheet_name) <= 100,
                "Invalid worksheet."
            )

            mapping_text = str(
                f.get("mapping", "")
            ).strip()

            mapping = None

            if mapping_text:

                mapping = parse_import_json(
                    mapping_text
                )

                require(
                    isinstance(mapping, dict),
                    "Invalid column selection."
                )

            header_text = str(
                f.get("has_header", "")
            ).strip().lower()

            require(
                header_text in (
                    "",
                    "true",
                    "false"
                ),
                "Invalid header selection."
            )

            has_header = (
                None
                if not header_text
                else header_text == "true"
            )

            upload = f.get("file")

            require(
                upload is not None
                and hasattr(upload, "read"),
                "Select an Excel file."
            )

            filename = str(
                getattr(upload, "filename", "")
            )

            require(
                filename.lower().endswith(".xlsx"),
                "Upload a .xlsx Excel file."
            )

            raw = await upload.read(
                student_import.MAX_FILE_BYTES + 1
            )

        result = await bounded_work(
            IMPORT_POOL,
            IMPORT_ADMISSION,
            ImportBusyError,
            student_import_preview,
            r,
            course,
            csrf,
            raw,
            sheet_name,
            mapping,
            has_header
        )

        return JSONResponse(result)

    except ImportBusyError:

        return import_busy_response()

    except ValueError as e:

        return import_error_response(e)

    except sqlite3.OperationalError:

        return import_busy_response()


def normalize_import_batch(rows):

    require(
        isinstance(rows, list)
        and 1 <= len(rows) <= IMPORT_BATCH_SIZE,
        "Invalid import batch."
    )

    normalized = []

    seen = set()

    for row in rows:

        require(
            isinstance(row, dict),
            "Invalid student record."
        )

        require(
            all(
                isinstance(row.get(key), str)
                for key in (
                    "student_id",
                    "name",
                    "group"
                )
            ),
            "Invalid student record."
        )

        student_id = (
            student_import.normalize_student_id(
                row["student_id"]
            )
        )

        name = student_import.normalize_name(
            row["name"]
        )

        group = student_import.normalize_group(
            row["group"]
        )

        key = student_id.casefold()

        require(
            key not in seen,
            "Duplicate student ID in batch."
        )

        seen.add(key)

        normalized.append({

            "student_id": student_id,

            "name": name,

            "group": group

        })

    return normalized


def commit_student_import(
    r,
    course,
    csrf,
    rows
):

    with db() as c:

        authorize_student_import(
            c,
            r,
            course,
            csrf
        )

    rows = normalize_import_batch(rows)

    prepared = {}

    # Password hashing takes place outside
    # the database write transaction.

    with db() as c:

        authorize_student_import(
            c,
            r,
            course,
            csrf
        )

        missing = []

        for row in rows:

            st = find_enrollment_student(
                c,
                row["student_id"]
            )

            if not st:

                missing.append(row)

    for row in missing:

        student_id = row["student_id"]

        prepared[
            student_id.casefold()
        ] = prepare_new_student(
            student_id,
            row["name"],
            row["group"]
        )

    result = {

        "created": 0,

        "enrolled": 0,

        "skipped": 0,

        "students": []
    }

    with db() as c:

        c.execute("BEGIN IMMEDIATE")

        u = authorize_student_import(
            c,
            r,
            course,
            csrf
        )

        for row in rows:

            student_id = row["student_id"]

            key = student_id.casefold()

            st = find_enrollment_student(
                c,
                student_id
            )

            created = False

            if not st:

                require(
                    key in prepared,
                    (
                        "Student account changed. "
                        "Please preview the file again."
                    )
                )

                st, created = create_enrollment_student(
                    c,
                    prepared[key]
                )

            enrolled = enroll_student_in_course(
                c,
                course,
                st
            )

            if created:

                result["created"] += 1

                weekly.record_audit(
                    c,
                    u,
                    "create_user",
                    (
                        f"Student {st['id']}, "
                        f"course {course}, "
                        f"Excel import"
                    )
                )

            if enrolled:

                result["enrolled"] += 1

                weekly.record_audit(
                    c,
                    u,
                    "enroll",
                    (
                        f"Course {course}, "
                        f"student {st['id']}, "
                        f"Excel import"
                    )
                )

            else:

                result["skipped"] += 1

            result["students"].append({

                "student_id": student_id,

                "name": st["name"],

                "group": st["group_code"],

                "created": created,

                "enrolled": enrolled

            })

    return result


@app.post("/student-import/commit")
async def confirm_student_import(r: Request):

    try:

        async with r.form(
            max_files=0,
            max_fields=5,
            max_part_size=65536
        ) as f:

            course = number(
                f,
                "course"
            )

            csrf = str(
                f.get("csrf", "")
            )

            rows = parse_import_json(
                f.get("rows", "")
            )

        result = await bounded_work(
            IMPORT_POOL,
            IMPORT_ADMISSION,
            ImportBusyError,
            commit_student_import,
            r,
            course,
            csrf,
            rows
        )

        return JSONResponse(result)

    except ImportBusyError:

        return import_busy_response()

    except ValueError as e:

        return import_error_response(e)

    except sqlite3.IntegrityError:

        return JSONResponse(
            {
                "message": (
                    "Duplicate or conflicting data. "
                    "Please preview the file again."
                )
            },
            status_code=409
        )

    except sqlite3.OperationalError:

        return import_busy_response()

# =========================================================
# ACTION PROCESSOR
# =========================================================

def process_action(r: Request, f):

    msg = "Saved successfully."

    a = str(
        f.get("action", "")
    )[:100]

    audit_target = ""

    with db() as c:

        u = user(c, r)

        if not u:

            return RedirectResponse(
                "/",
                303
            )

        try:

            require(
                secure_compare(
                    f.get("csrf", ""),
                    u["csrf"]
                ),
                "Invalid request. Refresh the page."
            )

            prepared_student = None

            if a == "enroll":

                require(
                    u["role"] == "instructor",
                    "Access denied."
                )

                course_id = number(f, "course")

                own(c, u, course_id)

                student_key = field(
                    f,
                    "student",
                    150
                )

                existing_student = find_enrollment_student(
                    c,
                    student_key
                )

                if not existing_student:

                    prepared_student = prepare_new_student(
                        student_key,
                        f.get("name", ""),
                        f.get("group", "")
                    )

            c.execute(
                "BEGIN IMMEDIATE"
            )

            # Revalidate identity after obtaining
            # the write transaction.

            u = user(c, r)

            if not u:

                return RedirectResponse(
                    "/",
                    303
                )

            require(
                secure_compare(
                    f.get("csrf", ""),
                    u["csrf"]
                ),
                "Invalid request. Refresh the page."
            )

            uid = u["id"]
            role = u["role"]

            # ---------------------------------------------
            # LOGOUT
            # ---------------------------------------------

            if a == "logout":

                c.execute("""

                    DELETE FROM logins

                    WHERE token=?

                """, (
                    digest(
                        r.cookies.get("sid", "")
                    ),
                ))

                weekly.record_audit(
                    c,
                    u,
                    "logout",
                    str(uid)
                )

                res = RedirectResponse(
                    "/",
                    303
                )

                res.delete_cookie(
                    "sid",
                    path="/",
                    secure=not DEV_MODE,
                    httponly=True,
                    samesite="strict"
                )

                return res

            # ---------------------------------------------
            # PROFILE
            # ---------------------------------------------

            elif a == "profile":

                require(
                    role != "student",
                    "Only administrators can change student names."
                )

                c.execute("""

                    UPDATE users

                    SET name=?

                    WHERE id=?

                """, (
                    field(f, "name", 100),
                    uid
                ))

                audit_target = str(uid)

            # ---------------------------------------------
            # CREATE USER
            # ---------------------------------------------

            elif a == "create_user":

                require(
                    role == "admin",
                    "Access denied."
                )

                newrole = f.get("role")

                require(
                    newrole in (
                        "student",
                        "instructor"
                    ),
                    "Invalid role."
                )

                new_user_id = add_user(
                    c,
                    f,
                    newrole
                )

                audit_target = str(
                    new_user_id
                )

            # ---------------------------------------------
            # EDIT USER
            # ---------------------------------------------

            elif a == "edit_user":

                require(
                    role == "admin",
                    "Access denied."
                )

                target_id = number(
                    f,
                    "user_id"
                )

                target = c.execute("""

                    SELECT *

                    FROM users

                    WHERE id=?

                    AND role IN(
                        'student',
                        'instructor'
                    )

                """, (
                    target_id,
                )).fetchone()

                require(
                    target,
                    "User not found."
                )

                name = field(
                    f,
                    "name",
                    100
                )

                email = field(
                    f,
                    "email",
                    150
                ).lower()

                require(
                    valid_email(email),
                    "Invalid email."
                )

                sid = (
                    field(
                        f,
                        "student_id",
                        60
                    )
                    if target["role"] == "student"
                    else None
                )

                group = (
                    weekly.group_code(
                        f.get("group")
                    )
                    if target["role"] == "student"
                    else ""
                )

                new_password = str(
                    f.get("password", "")
                )

                require(
                    not new_password
                    or 10 <= len(new_password) <= 128,
                    "Password must contain 10–128 characters."
                )

                final_password = (
                    password(new_password)
                    if new_password
                    else target["password"]
                )

                c.execute("""

                    UPDATE users

                    SET
                        name=?,
                        email=?,
                        student_id=?,
                        group_code=?,
                        password=?

                    WHERE id=?

                """, (
                    name,
                    email,
                    sid,
                    group,
                    final_password,
                    target_id
                ))

                if new_password:

                    c.execute("""

                        DELETE FROM logins

                        WHERE user_id=?

                    """, (
                        target_id,
                    ))

                    global_key = (
                        "account:"
                        + digest(
                            "user:" + str(target_id)
                        )
                    )

                    c.execute("""

                        DELETE FROM login_attempts

                        WHERE attempt_key=?

                    """, (
                        global_key,
                    ))

                if target["role"] == "student":

                    c.execute("""

                        UPDATE enrollments

                        SET group_code=?

                        WHERE student=?

                    """, (
                        group,
                        target_id
                    ))

                    c.execute("""

                        UPDATE week_roster

                        SET group_code=?

                        WHERE student=?

                        AND week IN(

                            SELECT id

                            FROM weeks

                            WHERE closed IS NULL

                        )

                    """, (
                        group,
                        target_id
                    ))

                audit_target = str(target_id)

            # ---------------------------------------------
            # DELETE USER
            # ---------------------------------------------

            elif a == "delete_user":

                require(
                    role == "admin",
                    "Access denied."
                )

                target_id = number(
                    f,
                    "user_id"
                )

                target = c.execute("""

                    SELECT id,role

                    FROM users

                    WHERE id=?

                """, (
                    target_id,
                )).fetchone()

                require(
                    target,
                    "User not found."
                )

                require(
                    target_id != uid,
                    "Cannot delete your own account."
                )

                require(
                    target["role"] != "admin",
                    "Cannot delete administrators."
                )

                if target["role"] == "instructor":

                    teacher_courses = c.execute("""

                        SELECT course

                        FROM course_instructors

                        WHERE instructor=?

                    """, (
                        target_id,
                    )).fetchall()

                    for course in teacher_courses:

                        co = course[0]

                        other = c.execute("""

                            SELECT instructor

                            FROM course_instructors

                            WHERE course=?
                            AND instructor<>?

                            LIMIT 1

                        """, (
                            co,
                            target_id
                        )).fetchone()

                        if not other:

                            replacement_id = number(
                                f,
                                "replacement_id"
                            )

                            replacement = c.execute("""

                                SELECT 1

                                FROM users

                                WHERE id=?
                                AND role='instructor'

                            """, (
                                replacement_id,
                            )).fetchone()

                            require(
                                replacement
                                and replacement_id != target_id,
                                "Select another instructor before deleting."
                            )

                            c.execute("""

                                INSERT INTO course_instructors

                                VALUES(?,?)

                            """, (
                                co,
                                replacement_id
                            ))

                            other = (
                                replacement_id,
                            )

                        c.execute("""

                            UPDATE courses

                            SET instructor=?

                            WHERE id=?
                            AND instructor=?

                        """, (
                            other[0],
                            co,
                            target_id
                        ))

                        c.execute("""

                            DELETE FROM course_instructors

                            WHERE course=?
                            AND instructor=?

                        """, (
                            co,
                            target_id
                        ))

                c.execute("""

                    DELETE FROM corrections

                    WHERE student=?

                """, (
                    target_id,
                ))

                c.execute("""

                    UPDATE corrections

                    SET reviewer=NULL

                    WHERE reviewer=?

                """, (
                    target_id,
                ))

                c.execute("""

                    DELETE FROM attendance

                    WHERE student=?

                """, (
                    target_id,
                ))

                c.execute("""

                    DELETE FROM week_roster

                    WHERE student=?

                """, (
                    target_id,
                ))

                c.execute("""

                    DELETE FROM enrollments

                    WHERE student=?

                """, (
                    target_id,
                ))

                c.execute("""

                    DELETE FROM logins

                    WHERE user_id=?

                """, (
                    target_id,
                ))

                c.execute("""

                    DELETE FROM users

                    WHERE id=?

                """, (
                    target_id,
                ))

                audit_target = str(target_id)

                msg = (
                    "User and associated data "
                    "deleted successfully."
                )

            # ---------------------------------------------
            # CREATE COURSE
            # ---------------------------------------------

            elif a == "course":

                require(
                    role == "instructor",
                    "Access denied."
                )

                co = c.execute("""

                    INSERT INTO courses(
                        name,
                        code,
                        instructor
                    )

                    VALUES(?,?,?)

                """, (
                    field(f, "name", 100),
                    field(f, "code", 40),
                    uid
                )).lastrowid

                c.execute("""

                    INSERT INTO course_instructors

                    VALUES(?,?)

                """, (
                    co,
                    uid
                ))

                for teacher in f.getlist(
                    "instructors"
                ):

                    tid = number(
                        {
                            "instructor": teacher
                        },
                        "instructor"
                    )

                    require(

                        c.execute("""

                            SELECT 1

                            FROM users

                            WHERE id=?
                            AND role='instructor'

                        """, (
                            tid,
                        )).fetchone(),

                        "Invalid instructor."
                    )

                    c.execute("""

                        INSERT OR IGNORE
                        INTO course_instructors

                        VALUES(?,?)

                    """, (
                        co,
                        tid
                    ))

                audit_target = str(co)

            # ---------------------------------------------
            # SHARE COURSE
            # ---------------------------------------------

            elif a == "share":

                require(
                    role == "instructor",
                    "Access denied."
                )

                co = number(
                    f,
                    "course"
                )

                own(
                    c,
                    u,
                    co
                )

                tid = number(
                    f,
                    "instructor"
                )

                require(

                    c.execute("""

                        SELECT 1

                        FROM users

                        WHERE id=?
                        AND role='instructor'

                    """, (
                        tid,
                    )).fetchone(),

                    "Invalid instructor."
                )

                c.execute("""

                    INSERT OR IGNORE
                    INTO course_instructors

                    VALUES(?,?)

                """, (
                    co,
                    tid
                ))

                audit_target = (
                    f"Course {co}, instructor {tid}"
                )

            # ---------------------------------------------
            # DELETE COURSE
            # ---------------------------------------------

            elif a == "delete_course":

                require(
                    role == "instructor",
                    "Access denied."
                )

                co = number(
                    f,
                    "course"
                )

                own(
                    c,
                    u,
                    co
                )

                msg = weekly.delete_course(
                    c,
                    co,
                    uid
                )

                audit_target = str(co)

            # ---------------------------------------------
            # ENROLL STUDENT
            # ---------------------------------------------

            elif a == "enroll":

                require(
                    role == "instructor",
                    "Access denied."
                )

                co = number(f, "course")

                own(c, u, co)

                key = field(
                    f,
                    "student",
                    150
                )

                st = find_enrollment_student(
                    c,
                    key
                )

                created = False

                if not st:

                    require(
                        prepared_student is not None,
                        "Student information is required."
                    )

                    st, created = create_enrollment_student(
                        c,
                        prepared_student
                    )

                enrolled = enroll_student_in_course(
                    c,
                    co,
                    st
                )

                if created:

                    weekly.record_audit(
                        c,
                        u,
                        "create_user",
                        f"Student {st['id']}, course {co}"
                    )

                if not enrolled:

                    msg = "Student is already enrolled."

                elif created:

                    msg = (
                        "Student account created "
                        "and enrolled successfully."
                    )

                else:

                    msg = "Student enrolled successfully."

                audit_target = (
                    f"Course {co}, student {st['id']}"
                )

            # ---------------------------------------------
            # UNENROLL STUDENT
            # ---------------------------------------------

            elif a == "unenroll":

                require(
                    role == "instructor",
                    "Access denied."
                )

                course_id = number(
                    f,
                    "course"
                )

                own(
                    c,
                    u,
                    course_id
                )

                student_key = field(
                    f,
                    "student",
                    150
                )

                student = c.execute("""

                    SELECT id

                    FROM users

                    WHERE role='student'

                    AND(
                        student_id=?
                        OR email=?
                    )

                """, (
                    student_key,
                    student_key
                )).fetchone()

                require(
                    student,
                    "Student not found."
                )

                student_id = student["id"]

                removed = c.execute("""

                    DELETE FROM enrollments

                    WHERE course=?
                    AND student=?

                """, (
                    course_id,
                    student_id
                ))

                require(
                    removed.rowcount == 1,
                    "Student is not enrolled in this course."
                )

                c.execute("""

                    DELETE FROM week_roster

                    WHERE student=?

                    AND week IN(

                        SELECT id

                        FROM weeks

                        WHERE course=?
                        AND closed IS NULL

                    )

                    AND NOT EXISTS(

                        SELECT 1

                        FROM attendance a

                        JOIN sessions s
                            ON s.id=a.session

                        WHERE s.week=week_roster.week
                        AND a.student=week_roster.student

                    )

                    AND NOT EXISTS(

                        SELECT 1

                        FROM corrections cr

                        JOIN sessions s
                            ON s.id=cr.session

                        WHERE s.week=week_roster.week
                        AND cr.student=week_roster.student

                    )

                """, (
                    student_id,
                    course_id
                ))

                msg = (
                    "Student removed from course. "
                    "Previous attendance history preserved."
                )

                audit_target = (
                    f"Course {course_id}, "
                    f"student {student_id}"
                )

            # ---------------------------------------------
            # START WEEK
            # ---------------------------------------------

            elif a == "week":

                require(
                    role == "instructor",
                    "Access denied."
                )

                co = number(
                    f,
                    "course"
                )

                own(
                    c,
                    u,
                    co
                )

                weekly.start_week(
                    c,
                    co,
                    f.get("restrict_group") == "1"
                )

                audit_target = str(co)

            # ---------------------------------------------
            # START GROUP SESSION
            # ---------------------------------------------

            elif a == "session":

                require(
                    role == "instructor",
                    "Access denied."
                )

                co = number(
                    f,
                    "course"
                )

                own(
                    c,
                    u,
                    co
                )

                mins = number(
                    f,
                    "minutes"
                )

                require(
                    1 <= mins <= 180,
                    "Duration must be 1–180 minutes."
                )

                group = weekly.group_code(
                    f.get("group")
                )

                weekly.start_group(
                    c,
                    co,
                    group,
                    mins,
                    f.get("restrict_group") == "1"
                )

                audit_target = (
                    f"Course {co}, group {group}"
                )

            # ---------------------------------------------
            # STOP GROUP SESSION
            # ---------------------------------------------

            elif a == "end":

                require(
                    role == "instructor",
                    "Access denied."
                )

                sid = number(
                    f,
                    "session"
                )

                s = c.execute("""

                    SELECT course

                    FROM sessions

                    WHERE id=?

                """, (
                    sid,
                )).fetchone()

                require(
                    s,
                    "Session not found."
                )

                own(
                    c,
                    u,
                    s["course"]
                )

                c.execute("""

                    UPDATE sessions

                    SET active=0

                    WHERE id=?

                """, (
                    sid,
                ))

                audit_target = str(sid)

            # ---------------------------------------------
            # FINISH WEEK
            # ---------------------------------------------

            elif a == "finish_week":

                require(
                    role == "instructor",
                    "Access denied."
                )

                wid = number(
                    f,
                    "week"
                )

                w = c.execute("""

                    SELECT *

                    FROM weeks

                    WHERE id=?

                """, (
                    wid,
                )).fetchone()

                require(
                    w,
                    "Session not found."
                )

                own(
                    c,
                    u,
                    w["course"]
                )

                weekly.finish_week(
                    c,
                    wid
                )

                audit_target = str(wid)

            # ---------------------------------------------
            # BLOCK MANUAL ATTENDANCE
            # ---------------------------------------------

            elif a == "checkin":

                raise ValueError(
                    "Use the live camera scanner "
                    "to register attendance."
                )

            # ---------------------------------------------
            # REQUEST CORRECTION
            # ---------------------------------------------

            elif a == "correction":

                require(
                    role == "student",
                    "Access denied."
                )

                sid = number(
                    f,
                    "session"
                )

                s = c.execute("""

                    SELECT s.*

                    FROM sessions s

                    JOIN week_roster e
                        ON e.week=s.week

                    WHERE s.id=?
                    AND e.student=?

                """, (
                    sid,
                    uid
                )).fetchone()

                require(
                    s,
                    "Session not found or access denied."
                )

                w = c.execute("""

                    SELECT closed

                    FROM weeks

                    WHERE id=?

                """, (
                    s["week"],
                )).fetchone()

                require(
                    w and w["closed"] is not None,
                    "Wait until the weekly session ends."
                )

                revoked = c.execute("""

                    SELECT 1

                    FROM attendance_revocations ar

                    JOIN sessions rs
                        ON rs.id=ar.session

                    WHERE rs.week=?

                    AND ar.student=?

                    LIMIT 1

                """, (
                    s["week"],
                    uid
                )).fetchone()

                require(
                    not revoked,
                    "Attendance revoked by the instructor "
                    "is not eligible for a correction request."
                )

                existing = c.execute("""

                    SELECT 1

                    FROM attendance a

                    JOIN sessions x
                        ON x.id=a.session

                    WHERE x.week=?
                    AND a.student=?

                """, (
                    s["week"],
                    uid
                )).fetchone()

                require(
                    not existing,
                    "You are already marked as present."
                )

                existing_request = c.execute("""

                    SELECT 1

                    FROM corrections cr

                    JOIN sessions x
                        ON x.id=cr.session

                    WHERE x.week=?
                    AND cr.student=?

                """, (
                    s["week"],
                    uid
                )).fetchone()

                require(
                    not existing_request,
                    "A correction request already exists."
                )

                correction_id = c.execute("""

                    INSERT INTO corrections(
                        session,
                        student,
                        reason,
                        created
                    )

                    VALUES(?,?,?,?)

                """, (
                    sid,
                    uid,
                    field(f, "reason", 1000),
                    int(time.time())
                )).lastrowid

                msg = (
                    "Correction request submitted successfully."
                )

                audit_target = str(
                    correction_id
                )

            # ---------------------------------------------
            # DECIDE CORRECTION
            # ---------------------------------------------
            elif a == "revoke_attendance":

                require(
                    role == "instructor",
                    "Access denied."
                )

                co = number(f, "course")

                own(c, u, co)

                wid = number(f, "week")

                student_id = field(
                    f,
                    "student_id",
                    60
                )

                reason = field(
                    f,
                    "reason",
                    1000
                )

                expected_session = number(
                    f,
                    "expected_session"
                )

                expected_student = number(
                    f,
                    "expected_student"
                )

                student = weekly.revoke_attendance(
                    c,
                    uid,
                    co,
                    wid,
                    student_id,
                    reason,
                    expected_session,
                    expected_student
                )

                msg = (
                    f"Attendance revoked successfully "
                    f"for {student['name']}. "
                    "Student marked as absent."
                )

                audit_target = (
                    f"Course {co}, week {wid}, "
                    f"student {student_id}, "
                    f"reason: {reason}"
                )

            elif a == "decide":

                require(
                    role == "instructor",
                    "Access denied."
                )

                cid = number(
                    f,
                    "correction"
                )

                cr = c.execute("""

                    SELECT cr.*,s.course

                    FROM corrections cr

                    JOIN sessions s
                        ON s.id=cr.session

                    WHERE cr.id=?

                """, (
                    cid,
                )).fetchone()

                require(
                    cr,
                    "Request not found."
                )

                own(
                    c,
                    u,
                    cr["course"]
                )

                decision = f.get(
                    "decision"
                )

                require(
                    decision in (
                        "approved",
                        "rejected"
                    ),
                    "Invalid decision."
                )

                require(
                    cr["status"] == "pending",
                    "Already decided."
                )

                note = field(
                    f,
                    "note",
                    1000
                )

                now = int(time.time())

                cur = c.execute("""

                    UPDATE corrections

                    SET
                        status=?,
                        decided=?,
                        reviewer=?,
                        decision_note=?

                    WHERE id=?
                    AND status='pending'

                """, (
                    decision,
                    now,
                    uid,
                    note,
                    cid
                ))

                require(
                    cur.rowcount == 1,
                    "Already decided."
                )

                if decision == "approved":

                    w = c.execute("""

                        SELECT week

                        FROM sessions

                        WHERE id=?

                    """, (
                        cr["session"],
                    )).fetchone()[0]

                    existing = c.execute("""

                        SELECT 1

                        FROM attendance a

                        JOIN sessions x
                            ON x.id=a.session

                        WHERE x.week=?
                        AND a.student=?

                    """, (
                        w,
                        cr["student"]
                    )).fetchone()

                    if not existing:

                        c.execute("""

                            INSERT OR IGNORE
                            INTO attendance

                            VALUES(?,?,?)

                        """, (
                            cr["session"],
                            cr["student"],
                            now
                        ))

                audit_target = (
                    f"Correction {cid}: {decision}"
                )

            else:

                raise ValueError(
                    "Unknown action."
                )

            # ---------------------------------------------
            # RECORD ACTIVITY
            # ---------------------------------------------

            if a in {
                "create_user",
                "edit_user",
                "delete_user",
                "course",
                "delete_course",
                "share",
                "enroll",
                "unenroll",
                "week",
                "session",
                "end",
                "finish_week",
                "decide",
                "correction",
                "revoke_attendance",
                "profile"
            }:

                if not audit_target:

                    audit_target = str(
                        f.get("user_id")
                        or f.get("course")
                        or f.get("week")
                        or f.get("session")
                        or f.get("correction")
                        or ""
                    )[:250]

                weekly.record_audit(
                    c,
                    u,
                    a,
                    audit_target
                )

            c.commit()

            current = user(c, r)

            if not current:

                return RedirectResponse(
                    "/",
                    303
                )

            return dashboard(
                c,
                r,
                current,
                msg
            )

        except (
            ValueError,
            sqlite3.IntegrityError,
            cv2.error,
            OverflowError
        ) as e:

            c.rollback()

            if isinstance(
                e,
                ValueError
            ):

                message = str(e)

            elif isinstance(
                e,
                sqlite3.IntegrityError
            ):

                message = (
                    "Duplicate or invalid data."
                )

            elif isinstance(
                e,
                OverflowError
            ):

                message = (
                    "Invalid numeric value."
                )

            else:

                message = (
                    "Unable to decode image."
                )

            lower_message = message.lower()

            if any(
                word in lower_message
                for word in (
                    "access denied",
                    "invalid request",
                    "only administrators",
                    "unknown action"
                )
            ):

                safe_audit(
                    u,
                    "denied",
                    a
                )

            current = user(c, r)

            if not current:

                return RedirectResponse(
                    "/",
                    303
                )

            return dashboard(
                c,
                r,
                current,
                message,
                True
            )


# =========================================================
# SAVE CAMERA ATTENDANCE
# =========================================================

def save_camera_attendance(
    request,
    token,
    csrf,
    browser_id=None,
    device_signal=None
):

    try:

        with db() as c:

            c.execute(
                "BEGIN IMMEDIATE"
            )

            u = user(
                c,
                request
            )

            if (
                not u
                or u["role"] != "student"
            ):

                return (
                    {
                        "message":
                            "Please sign in as a student."
                    },
                    403
                )

            if not secure_compare(
                csrf,
                u["csrf"]
            ):

                return (
                    {
                        "message":
                            "Invalid request."
                    },
                    403
                )

            checkin(
                c,
                u,
                token,
                browser_id,
                device_signal
            )

            return (
                {
                    "message":
                        "Attendance recorded successfully."
                },
                200
            )

    except ValueError as e:

        return (
            {
                "message": str(e)
            },
            400
        )

    except sqlite3.IntegrityError:

        return (
            {
                "message":
                    "Unable to record attendance."
            },
            400
        )

    except sqlite3.OperationalError:

        return (
            {
                "message":
                    "Server busy. Please try again."
            },
            503
        )


# =========================================================
# LIVE QR SCAN
# =========================================================

@app.post("/scan")
async def scan(r: Request):

    try:

        def get_csrf():

            with db() as c:

                u = user(c, r)

                if (
                    not u
                    or u["role"] != "student"
                ):

                    return None

                return u["csrf"]

        expected_csrf = await run_in_threadpool(
            get_csrf
        )

        if expected_csrf is None:

            return JSONResponse(
                {
                    "message":
                        "Please sign in as a student."
                },
                status_code=403
            )

        async with r.form(
            max_files=1,
            max_fields=8,
            max_part_size=4096
        ) as f:

            csrf = str(
                f.get("csrf", "")
            )

            if not secure_compare(
                csrf,
                expected_csrf
            ):

                return JSONResponse(
                    {
                        "message":
                            "Invalid request."
                    },
                    status_code=403
                )

            # Fast path:
            # QR has already been decoded on the phone.

            token = str(
                f.get("token", "")
            ).strip()

            upload = f.get("image")
            browser_id = browser_device_id(r)

            device_signal = normalize_device_signal(
                f.get("device_signal", "")
            )

            # Fallback:
            # Decode the camera frame on the server.

            if not token:

                if (
                    upload is None
                    or not hasattr(upload, "read")
                ):

                    return JSONResponse(
                        {
                            "message":
                                "Searching for QR..."
                        },
                        status_code=422
                    )

                raw = await upload.read(
                    MAX_CAMERA_BYTES + 1
                )

                token = await decode_camera_async(
                    raw
                )

                del raw

            if not token:

                return JSONResponse(
                    {
                        "message":
                            "Searching for QR..."
                    },
                    status_code=422
                )

            if len(token) > 512:

                return JSONResponse(
                    {
                        "message":
                            "Invalid QR code."
                    },
                    status_code=400
                )

        result, status = await run_in_threadpool(
            save_camera_attendance,
            r,
            token,
            csrf,
            browser_id,
            device_signal
        )

        headers = {}

        if status == 503:

            headers["Retry-After"] = "2"

        response = JSONResponse(
            result,
            status_code=status,
            headers=headers
        )

        if status == 200:

            set_device_cookie(
                response,
                browser_id
            )

        return response

    except CameraBusyError:

        return JSONResponse(
            {
                "message":
                    "Server busy. Retrying..."
            },
            status_code=503,
            headers={
                "Retry-After": "1"
            }
        )

    except ValueError as e:

        return JSONResponse(
            {
                "message": str(e)
            },
            status_code=400
        )

    except sqlite3.OperationalError:

        return JSONResponse(
            {
                "message":
                    "Server busy. Please try again."
            },
            status_code=503,
            headers={
                "Retry-After": "2"
            }
        )


# =========================================================
# ROTATING QR CODE
# =========================================================

@app.get("/qr/{sid}")
def qr(
    sid: int,
    r: Request
):

    if not valid_database_id(sid):

        return Response(
            status_code=400
        )

    with db() as c:

        u = user(c, r)

        if (
            not u
            or u["role"] != "instructor"
        ):

            return Response(
                status_code=403
            )

        session = c.execute("""

            SELECT
                s.*,
                w.closed AS week_closed

            FROM sessions s

            JOIN course_instructors ci
                ON ci.course=s.course

            JOIN weeks w
                ON w.id=s.week

            WHERE s.id=?
            AND ci.instructor=?

        """, (
            sid,
            u["id"]
        )).fetchone()

        now = time.time()

        if (
            not session
            or not session["active"]
            or session["expires"] <= now
            or session["week_closed"] is not None
        ):

            return Response(
                status_code=403
            )

        token = weekly.qr_token(
            session,
            at=now
        )

        session_expires = int(
            session["expires"] * 1000
        )

    # Generate QR after releasing the DB connection.

    stream = io.BytesIO()

    qrcode.make(token).save(
        stream,
        format="PNG"
    )

    server_slot = int(now) // 3

    next_refresh = (
        server_slot + 1
    ) * 3000

    return Response(

        content=stream.getvalue(),

        media_type="image/png",

        headers={
            "Cache-Control":
                "no-store, no-cache, must-revalidate",

            "Pragma":
                "no-cache",

            "X-Server-Time":
                str(
                    int(time.time() * 1000)
                ),

            "X-QR-Next-Refresh":
                str(next_refresh),

            "X-Session-Expires":
                str(session_expires)
        }
    )


# =========================================================
# EXCEL EXPORT
# =========================================================

@app.get("/export/{course}")
def export(
    course: int,
    r: Request,
    start: str = "",
    end: str = ""
):

    if not valid_database_id(course):

        return Response(
            status_code=400
        )

    with db() as c:

        u = user(c, r)

        if (
            not u
            or u["role"] != "instructor"
        ):

            return Response(
                status_code=403
            )

        try:

            own(
                c,
                u,
                course
            )

        except ValueError:

            return Response(
                status_code=403
            )

        try:

            groups = reports.normalize_report_groups(
                r.query_params.getlist("groups")
            )

            available = set(
                weekly.available_report_groups(
                    c,
                    course
                )
            )

            require(
                all(
                    group in available
                    for group in groups
                ),
                "Invalid group for this course."
            )

            content, header = reports.export_workbook(
                c,
                course,
                start,
                end,
                groups
            )

        except ValueError as e:

            return Response(
                str(e),
                status_code=400
            )

        return Response(

            content,

            media_type=(
                "application/vnd.openxmlformats-"
                "officedocument.spreadsheetml.sheet"
            ),

            headers={
                "Content-Disposition": header,
                "Cache-Control": "no-store"
            }
        )


# =========================================================
# DATABASE ERROR HANDLER
# =========================================================

@app.exception_handler(
    sqlite3.OperationalError
)
async def database_error_handler(
    r: Request,
    exc
):

    logger.warning(
        "Database operation failed."
    )

    headers = {
        "Retry-After": "2",
        "Cache-Control": "no-store"
    }

    if r.url.path == "/scan":

        return JSONResponse(
            {
                "message":
                    "Server busy. Please try again."
            },
            status_code=503,
            headers=headers
        )

    return Response(
        "Server busy. Please try again.",
        status_code=503,
        headers=headers
    )


# =========================================================
# DUPLICATE ROUTE PROTECTION
# =========================================================

def validate_routes():

    registered = set()

    for route in app.routes:

        methods = getattr(
            route,
            "methods",
            None
        )

        path = getattr(
            route,
            "path",
            None
        )

        if not methods or not path:
            continue

        for method in methods:

            key = (
                method,
                path
            )

            if key in registered:

                raise RuntimeError(
                    f"Duplicate route detected: "
                    f"{method} {path}"
                )

            registered.add(key)


validate_routes()


# =========================================================
# LOCAL SERVER
# =========================================================

if __name__ == "__main__":

    import uvicorn

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=8000,
        timeout_keep_alive=5
    )