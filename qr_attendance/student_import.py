import io
import re
import math
import zipfile
import unicodedata

from itertools import permutations

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter


# =========================================================
# CONFIGURATION
# =========================================================

MAX_FILE_BYTES = 1_400_000
MAX_UNCOMPRESSED_BYTES = 24_000_000
MAX_ZIP_ENTRIES = 200

MAX_ROWS = 1000
MAX_COLUMNS = 40

DETECTION_SAMPLE = 30

REQUIRED_FIELDS = (
    "student_id",
    "name",
    "group"
)


# =========================================================
# HEADER DETECTION
# =========================================================

HEADER_ALIASES = {

    "student_id": {
        "id",
        "student id",
        "student number",
        "student code",
        "student no",
        "university id",
        "university number",
        "academic id",
        "registration number",
        "sis id",
        "sis",
        "رقم الطالب",
        "كود الطالب",
        "الرقم الجامعي",
        "رقم الجامعي",
        "الرقم الاكاديمي",
        "الكود الجامعي",
        "رقم القيد",
        "الرقم",
        "الكود"
    },

    "name": {
        "name",
        "full name",
        "student name",
        "student full name",
        "arabic name",
        "english name",
        "الاسم",
        "اسم الطالب",
        "الاسم الكامل",
        "اسم الطالب بالكامل",
        "الاسم بالعربي",
        "الاسم بالانجليزي",
        "اسم"
    },

    "group": {
        "group",
        "group code",
        "group number",
        "student group",
        "section",
        "section number",
        "جروب",
        "الجروب",
        "المجموعة",
        "مجموعة",
        "رقم المجموعة",
        "السكشن",
        "سكشن",
        "الشعبة"
    }
}


def normalize_text(value):

    value = unicodedata.normalize(
        "NFKC",
        str(value or "")
    )

    result = []

    for char in value:

        if char.isdecimal():

            result.append(
                str(unicodedata.decimal(char))
            )

        else:

            result.append(char)

    return "".join(result).strip()


def normalize_header(value):

    value = normalize_text(value).casefold()

    value = re.sub(
        r"[\u064b-\u065f\u0670]",
        "",
        value
    )

    value = value.replace("ـ", "")

    for char in ("أ", "إ", "آ"):
        value = value.replace(char, "ا")

    value = re.sub(
        r"[\W_]+",
        " ",
        value
    )

    return " ".join(value.split())


NORMALIZED_ALIASES = {

    key: {
        normalize_header(alias)
        for alias in aliases
    }

    for key, aliases in HEADER_ALIASES.items()

}


# =========================================================
# CELL VALIDATION
# =========================================================

def cell_text(cell):

    value = cell.value

    if value is None:
        return ""

    if cell.data_type == "f":

        raise ValueError(
            "Formula cells are not allowed."
        )

    if isinstance(value, bool):

        raise ValueError(
            "Invalid cell value."
        )

    if isinstance(value, (int, float)):

        if isinstance(value, float):

            if not math.isfinite(value):

                raise ValueError(
                    "Invalid numeric value."
                )

            if value.is_integer():
                value = int(value)

        text = str(value)

        number_format = str(
            getattr(cell, "number_format", "")
        )

        if (
            isinstance(value, int)
            and value >= 0
            and re.fullmatch(
                r"0{1,60}",
                number_format
            )
        ):

            text = text.zfill(
                len(number_format)
            )

        return text

    return normalize_text(value)


def normalize_group(value):

    value = normalize_text(value).upper()

    value = re.sub(
        r"\s+",
        "",
        value
    )

    value = value.replace("–", "-")
    value = value.replace("—", "-")
    value = value.replace("−", "-")

    if not re.fullmatch(
        r"G?[1-9][0-9]{0,2}-[1-9][0-9]{0,2}",
        value
    ):

        raise ValueError(
            "Invalid group. Expected G1-2."
        )

    return "G" + value.removeprefix("G")


def normalize_student_id(value):

    value = normalize_text(value)

    if not re.fullmatch(
        r"[A-Za-z0-9_-]{1,60}",
        value
    ):

        raise ValueError(
            "Invalid student ID."
        )

    if not any(
        char.isdigit()
        for char in value
    ):

        raise ValueError(
            "Student ID must contain digits."
        )

    return value


def normalize_name(value):

    value = normalize_text(value)

    value = " ".join(
        value.split()
    )

    if not 1 <= len(value) <= 100:

        raise ValueError(
            "Invalid student name."
        )

    if not any(
        char.isalpha()
        for char in value
    ):

        raise ValueError(
            "Student name must contain letters."
        )

    if any(
        char.isdigit()
        for char in value
    ):

        raise ValueError(
            "Student name must not contain digits."
        )

    if re.search(
        r"[\x00-\x1f\x7f]",
        value
    ):

        raise ValueError(
            "Invalid characters in student name."
        )

    if value.startswith(
        ("=", "+", "-", "@")
    ):

        raise ValueError(
            "Invalid student name."
        )

    return value


# =========================================================
# AUTOMATIC COLUMN CLASSIFICATION
# =========================================================

def looks_like_group(value):

    try:

        normalize_group(value)
        return True

    except ValueError:

        return False


def looks_like_id(value):

    try:

        value = normalize_student_id(value)

        if looks_like_group(value):
            return False

        return True

    except ValueError:

        return False


def looks_like_name(value):

    try:

        normalize_name(value)
        return True

    except ValueError:

        return False


def header_mapping(row):

    matches = {
        key: []
        for key in REQUIRED_FIELDS
    }

    for index, value in enumerate(row):

        value = normalize_header(value)

        for key, aliases in (
            NORMALIZED_ALIASES.items()
        ):

            if value in aliases:

                matches[key].append(index)

    mapping = {

        key: columns[0]

        for key, columns in matches.items()

        if len(columns) == 1

    }

    ambiguous = any(
        len(columns) > 1
        for columns in matches.values()
    )

    recognized = sum(
        bool(columns)
        for columns in matches.values()
    )

    return mapping, recognized, ambiguous


def column_score(rows, column, validator):

    values = [

        row[column]

        for row in rows

        if column < len(row)
        and row[column]

    ]

    if not values:
        return 0.0

    valid = sum(
        validator(value)
        for value in values
    )

    return valid / len(values)


def detect_columns(rows, known=None):

    known = known or {}

    if not rows:
        return None

    sample = rows[:DETECTION_SAMPLE]

    width = max(
        len(row)
        for row in sample
    )

    validators = {

        "student_id": looks_like_id,

        "name": looks_like_name,

        "group": looks_like_group

    }

    candidates = {}

    for key in REQUIRED_FIELDS:

        if key in known:

            candidates[key] = [
                (known[key], 1.0)
            ]

            continue

        scores = []

        for column in range(width):

            score = column_score(
                sample,
                column,
                validators[key]
            )

            if score >= 0.70:

                scores.append(
                    (column, score)
                )

        candidates[key] = sorted(
            scores,
            key=lambda item: item[1],
            reverse=True
        )

        if not candidates[key]:
            return None

    possible = []

    allowed = {

        key: dict(values)

        for key, values in candidates.items()

    }

    columns = set()

    for values in candidates.values():

        columns.update(
            column
            for column, _ in values
        )

    for assignment in permutations(
        sorted(columns),
        3
    ):

        mapping = dict(
            zip(
                REQUIRED_FIELDS,
                assignment
            )
        )

        if not all(

            mapping[key] in allowed[key]

            for key in REQUIRED_FIELDS

        ):

            continue

        score = sum(

            allowed[key][mapping[key]]

            for key in REQUIRED_FIELDS

        )

        possible.append(
            (score, mapping)
        )

    if not possible:
        return None

    possible.sort(
        key=lambda item: item[0],
        reverse=True
    )

    best_score, best_mapping = possible[0]

    if best_score < 2.4:
        return None

    if len(possible) > 1:

        second_score = possible[1][0]

        if best_score - second_score < 0.20:

            return None

    return best_mapping


# =========================================================
# SAFE EXCEL READING
# =========================================================

def validate_excel_archive(raw):

    if not raw:

        raise ValueError(
            "The Excel file is empty."
        )

    if len(raw) > MAX_FILE_BYTES:

        raise ValueError(
            "Excel file is too large."
        )

    try:

        with zipfile.ZipFile(
            io.BytesIO(raw)
        ) as archive:

            entries = archive.infolist()

            if len(entries) > MAX_ZIP_ENTRIES:

                raise ValueError(
                    "Excel file is too complex."
                )

            total_size = sum(
                entry.file_size
                for entry in entries
            )

            if total_size > MAX_UNCOMPRESSED_BYTES:

                raise ValueError(
                    "Uncompressed Excel file is too large."
                )

            names = set(
                archive.namelist()
            )

            if "xl/workbook.xml" not in names:

                raise ValueError(
                    "Invalid XLSX workbook."
                )

            if any(

                name.lower().endswith(
                    "vbaproject.bin"
                )

                for name in names

            ):

                raise ValueError(
                    "Macro-enabled files are not allowed."
                )

            for entry in entries:

                if entry.flag_bits & 1:

                    raise ValueError(
                        "Encrypted files are not supported."
                    )

                if entry.filename.lower().endswith(
                    (".xml", ".rels")
                ):

                    content = archive.read(entry)

                    upper = content.replace(
                        b"\x00", b""
                    ).upper()

                    if (
                        b"<!DOCTYPE" in upper
                        or b"<!ENTITY" in upper
                    ):

                        raise ValueError(
                            "Unsafe Excel XML content."
                        )

    except (
        zipfile.BadZipFile,
        RuntimeError,
        NotImplementedError,
        OSError
    ):

        raise ValueError(
            "Upload a valid .xlsx Excel file."
        ) from None


def read_excel_rows(raw, sheet_name=None):

    validate_excel_archive(raw)

    workbook = None

    try:

        workbook = load_workbook(
            io.BytesIO(raw),
            read_only=True,
            data_only=False,
            keep_links=False
        )

        sheets = [

            sheet.title

            for sheet in workbook.worksheets

            if sheet.sheet_state == "visible"

        ]

        if not sheets:

            raise ValueError(
                "No visible worksheets found."
            )

        if sheet_name is None:
            sheet_name = sheets[0]

        if sheet_name not in sheets:

            raise ValueError(
                "Invalid worksheet."
            )

        sheet = workbook[sheet_name]

        if (
            sheet.max_row is not None
            and sheet.max_row > MAX_ROWS + 50
        ):

            raise ValueError(
                "Excel supports up to 1000 students per import."
            )

        if (
            sheet.max_column is not None
            and sheet.max_column > MAX_COLUMNS
        ):

            raise ValueError(
                "Excel file contains too many columns."
            )

        rows = []

        for row_number, cells in enumerate(

            sheet.iter_rows(
                max_row=MAX_ROWS + 51,
                max_col=MAX_COLUMNS
            ),

            start=1

        ):

            values = []

            for cell in cells:

                try:

                    values.append(
                        cell_text(cell)
                    )

                except ValueError:

                    values.append("=INVALID_CELL")

            while values and not values[-1]:

                values.pop()

            if not values:
                continue

            if row_number > MAX_ROWS + 50:

                raise ValueError(
                    "Excel row limit exceeded."
                )

            rows.append(
                (row_number, values)
            )

            if len(rows) > MAX_ROWS + 1:

                raise ValueError(
                    "Excel supports up to 1000 students per import."
                )

        return {
            "sheets": sheets,
            "sheet": sheet_name,
            "rows": rows
        }

    except ValueError:

        raise

    except Exception:

        raise ValueError(
            "Unable to read the Excel workbook."
        ) from None

    finally:

        if workbook is not None:
            workbook.close()


# =========================================================
# MANUAL COLUMN SELECTION
# =========================================================

def validate_manual_mapping(mapping, width):

    result = {}

    for key in REQUIRED_FIELDS:

        value = mapping.get(key)

        if isinstance(value, bool):

            raise ValueError(
                "Invalid column selection."
            )

        try:

            column = int(value) - 1

        except (
            ValueError,
            TypeError,
            OverflowError
        ):

            raise ValueError(
                "Select all required columns."
            ) from None

        if not 0 <= column < width:

            raise ValueError(
                "Invalid column selection."
            )

        result[key] = column

    if len(set(result.values())) != 3:

        raise ValueError(
            "Each field must use a different column."
        )

    return result


def get_value(row, index):

    if index >= len(row):
        return ""

    return row[index]


# =========================================================
# IMPORT PREVIEW
# =========================================================

def preview_students(
    raw,
    sheet_name=None,
    mapping=None,
    has_header=None
):

    workbook = read_excel_rows(
        raw,
        sheet_name
    )

    rows = workbook["rows"]

    if not rows:

        raise ValueError(
            "No student records found."
        )

    width = max(
        len(values)
        for _, values in rows
    )

    first_row = rows[0][1]

    known, recognized, ambiguous = (
        header_mapping(first_row)
    )

    if has_header is None:

        has_header = recognized > 0

    elif not isinstance(has_header, bool):

        raise ValueError(
            "Invalid header selection."
        )

    data_rows = (
        rows[1:]
        if has_header
        else rows
    )

    if not data_rows:

        raise ValueError(
            "No student records found."
        )

    if len(data_rows) > MAX_ROWS:

        raise ValueError(
            "Excel supports up to 1000 students per import."
        )

    columns = [

        {
            "index": index + 1,

            "letter": get_column_letter(
                index + 1
            ),

            "header": (
                get_value(first_row, index)
                if has_header
                else ""
            ),

            "examples": [

                get_value(values, index)

                for _, values in data_rows[:5]

            ]
        }

        for index in range(width)

    ]

    if mapping is not None:

        selected = validate_manual_mapping(
            mapping,
            width
        )

    elif has_header and ambiguous:

        selected = None

    else:

        selected = detect_columns(

            [
                values
                for _, values in data_rows
            ],

            known if has_header else {}

        )

    if selected is None:

        return {

            "status": "mapping_required",

            "sheets": workbook["sheets"],

            "sheet": workbook["sheet"],

            "has_header": has_header,

            "columns": columns,

            "students": [],

            "errors": [],

            "duplicates": []

        }

    students = []

    errors = []

    duplicates = []

    seen = {}
    conflicting_ids = set()

    for row_number, values in data_rows:

        try:

            student_id = normalize_student_id(
                get_value(
                    values,
                    selected["student_id"]
                )
            )

            name = normalize_name(
                get_value(
                    values,
                    selected["name"]
                )
            )

            group = normalize_group(
                get_value(
                    values,
                    selected["group"]
                )
            )

            row = {
                "row": row_number,
                "student_id": student_id,
                "name": name,
                "group": group
            }

            key = student_id.casefold()

            if key in seen:

                original = seen[key]

                if (
                    original["name"] != name
                    or original["group"] != group
                ):
                    conflicting_ids.add(key)
                    errors.append({
                        "row": row_number,
                        "message": (
                            "Duplicate student ID "
                            "with conflicting data."
                        )
                    })

                else:

                    duplicates.append(row)

                continue

            seen[key] = row

            students.append(row)

        except ValueError as e:

            errors.append({
                "row": row_number,
                "message": str(e)
            })

    valid_students = []

    for row in students:

        if row["student_id"].casefold() in conflicting_ids:

            errors.append({
                "row": row["row"],
                "message": (
                    "Conflicting student ID. "
                    "Correct the Excel file before importing."
                )
            })

        else:

            valid_students.append(row)

    students = valid_students
    return {

        "status": "ready",

        "sheets": workbook["sheets"],

        "sheet": workbook["sheet"],

        "has_header": has_header,

        "columns": columns,

        "mapping": {

            key: column + 1

            for key, column in selected.items()

        },

        "students": students,

        "errors": errors,

        "duplicates": duplicates,

        "summary": {

            "total": len(data_rows),

            "valid": len(students),

            "invalid": len(errors),

            "duplicates": len(duplicates)

        }

    }