import io
import re

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

from openpyxl import Workbook

from openpyxl.styles import (
    Alignment,
    Font,
    PatternFill,
    Border,
    Side
)

from openpyxl.worksheet.table import (
    Table,
    TableStyleInfo
)

from openpyxl.worksheet.page import PageMargins

from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE


# ==========================================
# CONFIGURATION
# ==========================================

CAIRO = ZoneInfo('Africa/Cairo')

NAVY = '17334D'
WHITE = 'FFFFFF'
TEXT = '243447'
MUTED = '64748B'
BORDER = '94A3B8'

GREEN = '166534'
RED = '991B1B'
AMBER = '92400E'

HEADER_ROW = 7
FIRST_DATA_ROW = 8
TOTAL_COLUMNS = 10

MAX_SQLITE_INTEGER = 9223372036854775807


COLORS = {
    'Present': ('DCFCE7', GREEN),
    'Absent': ('FECACA', RED),
    'Pending': ('FEF3C7', AMBER)
}


DEVICE_COLORS = (

    'DDD6FE',
    'BFDBFE',
    'FBCFE8',
    'A5F3FC',
    'FED7AA',
    'C7D2FE',
    '99F6E4',
    'E9D5FF',
    'F5D0FE',
    'CFFAFE',
    'D9F99D',
    'FDE68A',
    'D8B4FE',
    '93C5FD',
    'F9A8D4',
    'FDBA74',
    'A5B4FC',
    '5EEAD4',
    'BAE6FD',
    'E2E8F0'

)


HEADERS = [

    'Student ID',
    'Student Name',
    'Assigned Group',
    'Week No.',
    'Week Date',
    'Attended Group',
    'Check-in Time',
    'Status',
    'Correction',
    'Device Match'

]


COLUMN_WIDTHS = {

    'A': 17,
    'B': 30,
    'C': 18,
    'D': 13,
    'E': 19,
    'F': 18,
    'G': 25,
    'H': 15,
    'I': 18,
    'J': 34

}


# ==========================================
# SAFE EXCEL TEXT
# ==========================================

def clean_excel_text(value):

    if value is None:
        return ''

    value = str(value)

    value = ILLEGAL_CHARACTERS_RE.sub(
        '',
        value
    )

    value = re.sub(
        r'[\ud800-\udfff\ufffe\uffff]',
        '',
        value
    )

    return value[:32767]


def write_text(ws, row, col, value):

    cell = ws.cell(
        row=row,
        column=col,
        value=clean_excel_text(value)
    )

    cell.data_type = 's'

    return cell


# ==========================================
# DATE RANGE VALIDATION
# ==========================================

def parse_date(value):

    value = str(
        value or ''
    ).strip()

    if not value:
        return None

    if not re.fullmatch(
        r'\d{4}-\d{2}-\d{2}',
        value
    ):

        raise ValueError(
            'Invalid date range.'
        )

    return date.fromisoformat(value)


def date_range(start='', end=''):

    try:

        first = parse_date(start)
        last = parse_date(end)



        if first and last and first > last:

            raise ValueError

        lo = (

            int(
                datetime.combine(
                    first,
                    time.min,
                    CAIRO
                ).timestamp()
            )

            if first
            else -MAX_SQLITE_INTEGER

        )

        if last and last != date.max:

            hi = int(
                datetime.combine(
                    last + timedelta(days=1),
                    time.min,
                    CAIRO
                ).timestamp()
            )

        else:

            hi = MAX_SQLITE_INTEGER

        if not first and not last:

            period = 'All_Dates'

        elif first and not last:

            period = f'From_{first.isoformat()}'

        elif last and not first:

            period = f'Until_{last.isoformat()}'

        elif first == last:

            period = first.isoformat()

        else:

            period = (
                f'{first.isoformat()}'
                f'_to_{last.isoformat()}'
            )

        return lo, hi, period

    except (
        ValueError,
        OverflowError,
        OSError,
        TypeError
    ):

        raise ValueError(
            'Invalid date range.'
        ) from None


# ==========================================
# CAIRO DATE CONVERSION
# ==========================================

def cairo_datetime(timestamp):

    if timestamp is None:
        return None

    try:

        converted = datetime.fromtimestamp(
            timestamp,
            CAIRO
        ).replace(tzinfo=None)

        if converted.year < 1900:
            return None

        return converted

    except (
        ValueError,
        OverflowError,
        OSError,
        TypeError
    ):

        return None


# ==========================================
# ATTENDANCE STATUS
# ==========================================

def get_status(row):

    if row['revoked']:

        return 'Absent'

    if row['recorded'] is not None:

        return 'Present'

    if row['closed'] is None:

        return 'Pending'

    return 'Absent'

# ==========================================
# SAFE DOWNLOAD FILENAME
# ==========================================

def download_filename(course_name, period, groups=None):

    name = clean_excel_text(course_name)

    name = re.sub(
        r'[<>:"/\\|?*\x00-\x1f\x7f]',
        '_',
        name
    )

    name = re.sub(
        r'\s+',
        '_',
        name
    ).strip(' ._')

    name = name[:100] or 'Course'

    if re.fullmatch(
        r'CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]',
        name,
        re.IGNORECASE
    ):

        name = 'Course_' + name

    group_label = (
        '_'.join(groups)
        if groups
        else 'All_Groups'
    )

    return f'{name}_{group_label}_{period}.xlsx'


def content_disposition(filename):

    fallback = re.sub(
        r'[^A-Za-z0-9_.-]',
        '_',
        filename
    )

    if not fallback:

        fallback = 'Attendance_Report.xlsx'

    encoded = quote(
        filename,
        safe=''
    )

    return (
        f'attachment; filename="{fallback}"; '
        f"filename*=UTF-8''{encoded}"
    )


# ==========================================
# FETCH REPORT DATA
# ==========================================

def fetch_report_data(c, course, lo, hi, groups=None):

    rows = c.execute("""
        WITH report_rows AS (
            SELECT
                w.id AS week_id,
                u.id AS student_internal_id,
                u.student_id,
                u.name,
                e.group_code,
                w.number,
                w.created,
                w.closed,
                a.recorded,
                s.group_code AS attended_group,

                (
                    SELECT cr.status
                    FROM corrections cr
                    JOIN sessions cs ON cs.id=cr.session
                    WHERE cs.week=w.id AND cr.student=u.id
                    ORDER BY cr.id DESC LIMIT 1
                ) AS correction,

                EXISTS (
                    SELECT 1
                    FROM attendance_revocations ar
                    JOIN sessions rs ON rs.id=ar.session
                    WHERE rs.week=w.id AND ar.student=u.id
                ) AS revoked,

                EXISTS (
                    SELECT 1
                    FROM corrections cr
                    WHERE cr.session=a.session
                    AND cr.student=u.id
                    AND cr.status='approved'
                    AND cr.decided=a.recorded
                ) AS approved_correction,

                s.created AS attended_session_date

            FROM weeks w

            JOIN week_roster e ON e.week=w.id

            JOIN users u ON u.id=e.student

            LEFT JOIN attendance a ON a.student=u.id
                AND a.session=(
                    SELECT aa.session
                    FROM attendance aa
                    JOIN sessions ss ON ss.id=aa.session
                    WHERE ss.week=w.id AND aa.student=u.id
                    ORDER BY aa.recorded, aa.session
                    LIMIT 1
                )

            LEFT JOIN sessions s ON s.id=a.session

            WHERE w.course=?
        )

        SELECT r.*
        FROM report_rows r

        WHERE (
            (
                r.recorded IS NOT NULL

                AND CASE
                    WHEN r.approved_correction
                    THEN r.attended_session_date
                    ELSE r.recorded
                END >= ?

                AND CASE
                    WHEN r.approved_correction
                    THEN r.attended_session_date
                    ELSE r.recorded
                END < ?
            )

            OR (
                r.recorded IS NULL

                AND (
                    EXISTS (
                        SELECT 1
                        FROM sessions gs
                        WHERE gs.week=r.week_id
                        AND gs.group_code=r.group_code
                        AND COALESCE(r.group_code, '') <> ''
                        AND gs.created>=?
                        AND gs.created<?
                    )

                    OR (
                        NOT EXISTS (
                            SELECT 1
                            FROM sessions gs
                            WHERE gs.week=r.week_id
                            AND gs.group_code=r.group_code
                            AND COALESCE(r.group_code, '') <> ''
                        )

                        AND r.created>=?
                        AND r.created<?
                    )
                )
            )
        )

        ORDER BY
            r.number,
            r.name,
            r.student_internal_id

    """, (
        course,
        lo,
        hi,
        lo,
        hi,
        lo,
        hi
    )).fetchall()

    if not groups:
        return rows

    selected_groups = set(groups)

    return [
        row for row in rows
        if row['group_code'] in selected_groups
        or (
            not row['approved_correction']
            and row['attended_group'] in selected_groups
        )
    ]
# ==========================================
# DEVICE MATCH DETECTION
# ==========================================

def fetch_device_matches(c, course, lo, hi):

    exists = c.execute("""

        SELECT 1

        FROM sqlite_master

        WHERE type='table'

        AND name='attendance_devices'

    """).fetchone()

    if not exists:

        return {}

    device_rows = c.execute("""

        SELECT

            w.id AS week_id,

            w.number AS week_number,

            d.student,

            d.browser_hash,

            d.device_hash

        FROM attendance_devices d

        JOIN attendance a

            ON a.session=d.session

            AND a.student=d.student

        JOIN sessions s
            ON s.id=a.session

        JOIN weeks w
            ON w.id=s.week

        JOIN week_roster e

            ON e.week=w.id

            AND e.student=d.student

        WHERE w.course=?

        AND w.created>=?

        AND w.created<?

        ORDER BY

            w.number,

            w.id,

            d.student

    """, (
        course,
        lo,
        hi
    ))

    browser_groups = defaultdict(set)

    device_groups = defaultdict(set)

    week_numbers = {}

    for row in device_rows:

        week = row['week_id']

        student = row['student']

        week_numbers[week] = row['week_number']

        browser_hash = row['browser_hash']

        device_hash = row['device_hash']

        if browser_hash:

            browser_groups[
                (week, browser_hash)
            ].add(student)

        if device_hash:

            device_groups[
                (week, device_hash)
            ].add(student)

    results = {}

    counters = defaultdict(int)

    color_index = 0

    def apply_groups(groups, kind):

        nonlocal color_index

        ordered_groups = sorted(

            groups.items(),

            key=lambda item: (

                week_numbers.get(
                    item[0][0],
                    0
                ),

                item[0][0],

                tuple(
                    sorted(item[1])
                ),

                item[0][1]

            )

        )

        for (week, _), students in ordered_groups:

            # A single student is not a match.

            if len(students) < 2:

                continue

            # Do not create another possible-device
            # group if all students already share
            # one confirmed browser identifier.

            if kind == 'device':

                existing_browser_groups = [

                    results.get(
                        (week, student),
                        {}
                    ).get('browser_labels', [])

                    for student in students

                ]

                if all(existing_browser_groups):

                    common = set(
                        existing_browser_groups[0]
                    )

                    for labels in existing_browser_groups[1:]:

                        common.intersection_update(
                            labels
                        )

                    if common:

                        continue

            counters[
                (week, kind)
            ] += 1

            number = counters[
                (week, kind)
            ]

            prefix = (
                'B'
                if kind == 'browser'
                else 'D'
            )

            label = (
                f"W{week_numbers[week]}"
                f"-{prefix}{number}"
            )

            color = DEVICE_COLORS[
                color_index % len(DEVICE_COLORS)
            ]

            color_index += 1

            for student in sorted(students):

                key = (
                    week,
                    student
                )

                entry = results.setdefault(

                    key,

                    {
                        'browser_labels': [],
                        'device_labels': [],
                        'color': None,
                        'kind': None
                    }

                )

                if kind == 'browser':

                    entry[
                        'browser_labels'
                    ].append(label)

                else:

                    entry[
                        'device_labels'
                    ].append(label)

                # Browser matches take priority
                # over weaker device similarities.

                if entry['color'] is None:

                    entry['color'] = color

                    entry['kind'] = kind

    apply_groups(
        browser_groups,
        'browser'
    )

    apply_groups(
        device_groups,
        'device'
    )

    for entry in results.values():

        labels = []

        if entry['browser_labels']:

            labels.append(

                'Browser match: '

                + ', '.join(
                    entry['browser_labels']
                )

            )

        if entry['device_labels']:

            labels.append(

                'Possible device: '

                + ', '.join(
                    entry['device_labels']
                )

            )

        entry['label'] = ' | '.join(labels)

    return results


# ==========================================
# REPORT SUMMARY
# ==========================================

def calculate_summary(rows):

    counts = {

        'Present': 0,

        'Absent': 0,

        'Pending': 0

    }

    completed_present = 0

    completed_total = 0

    for row in rows:

        status = get_status(row)

        counts[status] += 1

        if row['closed'] is not None:

            completed_total += 1

            if status == 'Present':

                completed_present += 1

    rate = (

        completed_present / completed_total

        if completed_total

        else None

    )

    return counts, rate


# ==========================================
# EXPORT EXCEL WORKBOOK
# ==========================================

def normalize_report_groups(groups):

    if not groups:

        return []

    if isinstance(groups, str):

        groups = [groups]

    normalized = set()

    for value in groups:

        value = str(value).strip().upper()

        if not re.fullmatch(
            r'G?[1-9][0-9]{0,2}-[1-9][0-9]{0,2}',
            value
        ):

            raise ValueError('Invalid group.')

        normalized.add(
            'G' + value.removeprefix('G')
        )

    return sorted(

        normalized,

        key=lambda group: tuple(
            int(part)
            for part in group[1:].split('-')
        )

    )


def export_workbook(
    c,
    course,
    start='',
    end='',
    groups=None
):

    if (

        not isinstance(course, int)

        or isinstance(course, bool)

        or not 1 <= course <= MAX_SQLITE_INTEGER

    ):

        raise ValueError(
            'Invalid course.'
        )

    lo, hi, period = date_range(
        start,
        end
    )

    co = c.execute("""

        SELECT

            name,

            code

        FROM courses

        WHERE id=?

    """, (
        course,
    )).fetchone()

    if not co:

        raise ValueError(
            'Course not found.'
        )

    groups = normalize_report_groups(groups)

    rows = fetch_report_data(
        c,
        course,
        lo,
        hi,
        groups
    )

    device_matches = fetch_device_matches(
        c,
        course,
        -MAX_SQLITE_INTEGER,
        MAX_SQLITE_INTEGER
    )

    filename = download_filename(
        co['code'],
        period,
        groups
    )

    counts, rate = calculate_summary(rows)

    flagged_rows = sum(

        1

        for row in rows

        if (get_status(row) == 'Present' or row['revoked'])

        and (

            row['week_id'],

            row['student_internal_id']

        ) in device_matches

    )


    # ======================================
    # CREATE WORKBOOK
    # ======================================

    wb = Workbook()

    ws = wb.active

    ws.title = 'Attendance'

    ws.sheet_view.showGridLines = True

    ws.sheet_view.zoomScale = 85

    ws.sheet_properties.tabColor = NAVY


    # ======================================
    # REUSABLE STYLES
    # ======================================

    thin_border = Side(
        style='thin',
        color=BORDER
    )

    cell_border = Border(
        top=thin_border,
        bottom=thin_border,
        left=thin_border,
        right=thin_border
    )

    header_font = Font(
        name='Calibri',
        color=WHITE,
        bold=True,
        size=11
    )

    header_fill = PatternFill(
        'solid',
        fgColor=NAVY
    )

    header_alignment = Alignment(
        horizontal='center',
        vertical='center',
        wrap_text=True
    )

    center_alignment = Alignment(
        horizontal='center',
        vertical='center',
        wrap_text=True
    )

    name_alignment = Alignment(
        horizontal='left',
        vertical='center',
        wrap_text=True,
        indent=1
    )

    fills = {

        'PresentEven': PatternFill(
            'solid',
            fgColor=WHITE
        ),

        'PresentOdd': PatternFill(
            'solid',
            fgColor='F8FAFC'
        ),

        'Absent': PatternFill(
            'solid',
            fgColor='FECACA'
        ),

        'Pending': PatternFill(
            'solid',
            fgColor='FFFBEB'
        ),

        'PresentStatus': PatternFill(
            'solid',
            fgColor='DCFCE7'
        ),

        'PendingStatus': PatternFill(
            'solid',
            fgColor='FEF3C7'
        )

    }

    device_fills = {

        color: PatternFill(
            'solid',
            fgColor=color
        )

        for color in DEVICE_COLORS

    }

    fonts = {

        'Present': Font(
            name='Calibri',
            size=11,
            color=TEXT
        ),

        'Absent': Font(
            name='Calibri',
            size=11,
            color=RED
        ),

        'Pending': Font(
            name='Calibri',
            size=11,
            color=AMBER
        )

    }

    status_fonts = {

        'Present': Font(
            name='Calibri',
            size=11,
            bold=True,
            color=GREEN
        ),

        'Absent': Font(
            name='Calibri',
            size=11,
            bold=True,
            color=RED
        ),

        'Pending': Font(
            name='Calibri',
            size=11,
            bold=True,
            color=AMBER
        )

    }

    browser_match_font = Font(
        name='Calibri',
        size=10,
        bold=True,
        color=NAVY
    )

    possible_match_font = Font(
        name='Calibri',
        size=10,
        bold=True,
        color=AMBER
    )


    # ======================================
    # MERGED SUMMARY BLOCK
    # ======================================

    def merged_block(
        row,
        first_col,
        last_col,
        value,
        background,
        foreground,
        size=12,
        bold=False,
        align='center'
    ):

        ws.merge_cells(
            start_row=row,
            start_column=first_col,
            end_row=row,
            end_column=last_col
        )

        fill = PatternFill(
            'solid',
            fgColor=background
        )

        for col in range(
            first_col,
            last_col + 1
        ):

            ws.cell(
                row,
                col
            ).fill = fill

        if isinstance(value, str):

            cell = write_text(
                ws,
                row,
                first_col,
                value
            )

        else:

            cell = ws.cell(
                row,
                first_col,
                value
            )

        cell.font = Font(
            name='Calibri',
            size=size,
            bold=bold,
            color=foreground
        )

        cell.alignment = Alignment(
            horizontal=align,
            vertical='center',
            wrap_text=True,
            indent=1 if align == 'left' else 0
        )

        return cell


    # ======================================
    # COURSE TITLE
    # ======================================

    merged_block(
        1,
        1,
        TOTAL_COLUMNS,
        co['name'],
        NAVY,
        WHITE,
        size=23,
        bold=True,
        align='left'
    )

    display_period = period.replace(
        '_',
        ' '
    )

    merged_block(
        2,
        1,
        TOTAL_COLUMNS,
        (
            f"{co['code']} | Attendance Report | "
            f"{', '.join(groups) if groups else 'All Groups'} | "
            f"{display_period} | Cairo Time"
        ),
        'F1F5F9',
        MUTED,
        size=11,
        align='left'
    )

    ws.row_dimensions[1].height = 38

    ws.row_dimensions[2].height = 27


    # ======================================
    # SUMMARY CARDS
    # ======================================

    statistics = [

        (
            'TOTAL RECORDS',
            len(rows),
            1,
            2,
            'F1F5F9',
            NAVY
        ),

        (
            'PRESENT',
            counts['Present'],
            3,
            4,
            'DCFCE7',
            GREEN
        ),

        (
            'ABSENT',
            counts['Absent'],
            5,
            6,
            'FEE2E2',
            RED
        ),

        (
            'PENDING',
            counts['Pending'],
            7,
            10,
            'FEF3C7',
            AMBER
        )

    ]

    for (
        label,
        value,
        left,
        right,
        background,
        foreground
    ) in statistics:

        merged_block(
            3,
            left,
            right,
            label,
            background,
            foreground,
            size=11,
            bold=True
        )

        merged_block(
            4,
            left,
            right,
            value,
            background,
            foreground,
            size=24,
            bold=True
        )

    ws.row_dimensions[3].height = 23

    ws.row_dimensions[4].height = 38


    # ======================================
    # COMPLETED ATTENDANCE RATE
    # ======================================

    merged_block(
        5,
        1,
        2,
        'Completed attendance rate',
        'F8FAFC',
        TEXT,
        size=11,
        bold=True,
        align='left'
    )

    rate_cell = merged_block(
        5,
        3,
        4,
        rate if rate is not None else 'N/A',
        'F8FAFC',
        NAVY,
        size=13,
        bold=True
    )

    if rate is not None:

        rate_cell.number_format = '0.0%'

    merged_block(
        5,
        5,
        TOTAL_COLUMNS,
        'Open weeks are excluded from this rate',
        'F8FAFC',
        MUTED,
        size=10
    )

    ws.row_dimensions[5].height = 28


    # ======================================
    # DEVICE MATCH LEGEND
    # ======================================

    merged_block(
        6,
        1,
        TOTAL_COLUMNS,
        (
            f"Flagged records: {flagged_rows} | "
            "B = Same browser identifier | "
            "D = Possible device similarity | "
            "Match groups require review; "
            "not proof of cheating."
        ),
        'EEF2FF',
        NAVY,
        size=10,
        bold=True,
        align='left'
    )

    ws.row_dimensions[6].height = 30


    # ======================================
    # TABLE HEADERS
    # ======================================

    for col, header in enumerate(
        HEADERS,
        1
    ):

        cell = write_text(
            ws,
            HEADER_ROW,
            col,
            header
        )

        cell.font = header_font

        cell.fill = header_fill

        cell.alignment = header_alignment

        cell.border = cell_border

    ws.row_dimensions[
        HEADER_ROW
    ].height = 32


    # ======================================
    # ATTENDANCE DATA
    # ======================================

    for i, row in enumerate(
        rows,
        FIRST_DATA_ROW
    ):

        status = get_status(row)

        assigned_group = (

            row['group_code']

            or 'Unassigned'

        )

        correction = str(

            row['correction'] or ''

        ).strip().lower()

        approved_correction = bool(
            row['approved_correction']
        )

        if row['revoked']:

            correction = 'revoked'

        attended_group = ''

        if (

            (status == 'Present' or row['revoked'])

            and not approved_correction

        ):

            attended_group = (

                row['attended_group']

                or 'Unknown'

            )


        # Device matching is only relevant
        # to successfully recorded attendance.

        device_match = None

        if status == 'Present' or row['revoked']:

            device_match = device_matches.get((

                row['week_id'],

                row['student_internal_id']

            ))


        # Student ID

        student_id_cell = write_text(
            ws,
            i,
            1,
            row['student_id'] or ''
        )

        student_id_cell.number_format = '@'


        # Student name

        write_text(
            ws,
            i,
            2,
            row['name']
        )


        # Assigned group

        write_text(
            ws,
            i,
            3,
            assigned_group
        )


        # Weekly session number

        ws.cell(
            i,
            4,
            row['number']
        )


        # Weekly session date

        week_date = cairo_datetime(
            row['created']
        )

        if week_date is not None:

            date_cell = ws.cell(
                i,
                5,
                week_date
            )

            date_cell.number_format = (
                'dd mmm yyyy'
            )


        # Actual attended group

        write_text(
            ws,
            i,
            6,
            attended_group
        )


        # Real check-in time

        if (

            row['recorded'] is not None

            and not approved_correction

        ):

            recorded = cairo_datetime(
                row['recorded']
            )

            if recorded is not None:

                recorded_cell = ws.cell(
                    i,
                    7,
                    recorded
                )

                recorded_cell.number_format = (
                    'dd mmm yy hh:mm AM/PM'
                )


        # Attendance status

        write_text(
            ws,
            i,
            8,
            status
        )


        # Correction status

        write_text(
            ws,
            i,
            9,
            correction.capitalize()
            if correction
            else ''
        )


        # Device match

        write_text(
            ws,
            i,
            10,
            device_match['label']
            if device_match
            else ''
        )


        # ==================================
        # COLOR THE FULL ROW
        # ==================================

        if status == 'Present':

            fill_key = (

                'PresentEven'

                if i % 2 == 0

                else 'PresentOdd'

            )

        else:

            fill_key = status

        row_fill = fills[fill_key]

        row_font = fonts[status]

        if device_match and status == 'Present':

            row_fill = device_fills[
                device_match['color']
            ]

        for col in range(
            1,
            TOTAL_COLUMNS + 1
        ):

            cell = ws.cell(
                i,
                col
            )

            cell.fill = row_fill

            cell.font = row_font

            cell.border = cell_border

            cell.alignment = (

                name_alignment

                if col == 2

                else center_alignment

            )

        status_cell = ws.cell(
            i,
            8
        )

        status_cell.font = status_fonts[
            status
        ]

        # Preserve the matching color across
        # the complete suspicious row.

        if status == 'Present':

            if not device_match:

                status_cell.fill = fills[
                    'PresentStatus'
                ]

        elif status == 'Pending':

            status_cell.fill = fills[
                'PendingStatus'
            ]

        if device_match:

            device_cell = ws.cell(
                i,
                10
            )

            device_cell.fill = device_fills[
                device_match['color']
            ]

            device_cell.font = (

                browser_match_font

                if device_match['kind'] == 'browser'

                else possible_match_font

            )

        ws.row_dimensions[i].height = (

            48

            if device_match

            else 30

        )


    # ======================================
    # EMPTY REPORT
    # ======================================

    endrow = max(
        FIRST_DATA_ROW,
        HEADER_ROW + len(rows)
    )

    if not rows:

        empty_cell = write_text(
            ws,
            FIRST_DATA_ROW,
            2,
            'No records found'
        )

        empty_cell.font = Font(
            name='Calibri',
            italic=True,
            color=MUTED
        )

        empty_cell.alignment = name_alignment

        ws.row_dimensions[
            FIRST_DATA_ROW
        ].height = 30


    # ======================================
    # EXCEL TABLE
    # ======================================

    table = Table(
        displayName='AttendanceRecords',
        ref=f'A{HEADER_ROW}:J{endrow}'
    )

    table.tableStyleInfo = TableStyleInfo(
        name='TableStyleLight1',
        showFirstColumn=False,
        showLastColumn=False,
        showRowStripes=False,
        showColumnStripes=False
    )

    ws.add_table(table)


    # ======================================
    # COLUMN WIDTHS
    # ======================================

    for column, width in COLUMN_WIDTHS.items():

        ws.column_dimensions[
            column
        ].width = width


    # ======================================
    # FREEZE TABLE HEADER
    # ======================================

    ws.freeze_panes = 'A8'


    # ======================================
    # PRINT SETTINGS
    # ======================================

    ws.print_area = f'A1:J{endrow}'

    ws.print_title_rows = '7:7'

    ws.sheet_properties.pageSetUpPr.fitToPage = True

    ws.page_setup.orientation = 'landscape'

    ws.page_setup.paperSize = ws.PAPERSIZE_A4

    ws.page_setup.fitToWidth = 1

    ws.page_setup.fitToHeight = 0

    ws.print_options.horizontalCentered = True

    ws.page_margins = PageMargins(
        left=0.25,
        right=0.25,
        top=0.4,
        bottom=0.4,
        header=0.15,
        footer=0.15
    )


    # ======================================
    # PRINT FOOTER
    # ======================================

    ws.oddFooter.center.text = (
        'QR Attendance System'
    )

    ws.oddFooter.right.text = (
        'Page &P of &N'
    )


    # ======================================
    # SAVE WORKBOOK IN MEMORY
    # ======================================

    stream = io.BytesIO()

    try:

        wb.save(stream)

        content = stream.getvalue()

    finally:

        wb.close()

        stream.close()


    # ======================================
    # DOWNLOAD RESPONSE
    # ======================================

    header = content_disposition(
        filename
    )

    return content, header