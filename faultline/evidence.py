"""Turns a folder of unknown layout into typed, citable records.

Files are recognised by what they contain, not by what they are called; names are only a hint. Every
record knows its source and locator, and resolve() can fetch the same text again from the original, which
is how citations are checked.
"""
import csv
import io
import json
import os
import re
import sqlite3
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import gitread, structured
from .redact import Redactor

MAX_BYTES = 40_000_000
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", ".idea", ".vscode"}
CODE = {".py", ".sql", ".java", ".scala", ".js", ".ts", ".go", ".sh", ".ps1", ".rb", ".kt", ".r", ".ipynb"}
LEVELS = {"TRACE": "DEBUG", "DEBUG": "DEBUG", "INFO": "INFO", "NOTICE": "INFO", "DEFAULT": "INFO", "WARN": "WARN",
          "WARNING": "WARN", "ERROR": "ERROR", "ERR": "ERROR", "SEVERE": "ERROR", "CRITICAL": "ERROR", "FATAL": "ERROR",
          "ALERT": "ERROR", "EMERGENCY": "ERROR"}


@dataclass
class Record:
    kind: str  # log, alert, change, ticket, metric, config, doc, code
    source: str
    locator: str
    text: str
    time: datetime | None = None
    level: str | None = None
    component: str | None = None
    fields: dict = field(default_factory=dict)


@dataclass
class Point:
    time: datetime
    value: float
    source: str
    locator: str


@dataclass
class Series:
    name: str
    entity: str
    metric: str
    points: list


@dataclass
class Column:
    first_line: int
    nulls: int = 0
    kinds: set = field(default_factory=set)


@dataclass
class Dataset:
    source: str
    group: str  # the path with dates removed, so daily files line up
    period: str | None
    rows: int
    columns: dict
    stats: dict
    forms: dict = field(default_factory=dict)  # column -> how its values are written -> share


@dataclass
class Store:
    root: Path
    redactor: Redactor
    records: list = field(default_factory=list)
    datasets: list = field(default_factory=list)
    series: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    repos: list = field(default_factory=list)

    def of(self, *kinds):
        return [r for r in self.records if r.kind in kinds]


# ---------------------------------------------------------------- time

ISO = r"\d{4}[-/]\d{2}[-/]\d{2}(?:T|,? )\d{2}:\d{2}(?::\d{2}(?:[.,]\d{1,9})?)?\s?(?:Z\b|UTC\b|[+-]\d{2}:?\d{2}\b)?"
CLF = r"\d{2}/[A-Z][a-z]{2}/\d{4}:\d{2}:\d{2}:\d{2} [+-]\d{4}"
SYSLOG = r"[A-Z][a-z]{2} [ \d]\d \d{2}:\d{2}:\d{2}"
GITLOG = r"[A-Z][a-z]{2} [A-Z][a-z]{2} +\d{1,2} \d{2}:\d{2}:\d{2} \d{4} [+-]\d{4}"
MAIL = r"\d{1,2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} [+-]\d{4}"
STAMP = re.compile(f"({ISO})|({CLF})|({GITLOG})|({MAIL})|({SYSLOG})")
TIME_KEYS = ("timestamp", "time", "fired_at", "triggered_at", "detected_at", "starts_at", "startsat", "event_time",
             "eventtime", "occurred_at", "created_at", "date", "datetime", "ts", "@timestamp", "committed_at", "author_date",
             "commit_date", "deployed_at", "changed_at", "started_at", "start_time", "receivetimestamp", "opened",
             "opened_at", "at", "when", "logged_at", "updated_at")


def parse_time(value, year=None):
    """Best-effort timestamp to UTC. Times without a zone are read as UTC."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        for scale in (1, 1e3, 1e6, 1e9):
            if 946684800 <= value / scale <= 4102444800:
                return datetime.fromtimestamp(value / scale, timezone.utc)
        return None
    text = str(value).strip()
    match = STAMP.search(text)
    if not match:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
        return parse_time(float(text)) if re.fullmatch(r"\d{10}(\.\d+)?|\d{13}|\d{16}|\d{19}", text) else None
    try:
        if match[1]:
            clean = match[1].replace(", ", " ").replace("/", "-").replace(",", ".").replace("UTC", "Z").replace("Z", "+00:00")
            clean = re.sub(r"\s(?=[+-]\d{2}:?\d{2}$)", "", clean)
            clean = re.sub(r"(\.\d{6})\d+", r"\1", clean)
            stamp = datetime.fromisoformat(clean.strip())
        elif match[2]:
            stamp = datetime.strptime(match[2], "%d/%b/%Y:%H:%M:%S %z")
        elif match[3]:
            stamp = datetime.strptime(match[3], "%a %b %d %H:%M:%S %Y %z")
        elif match[4]:
            stamp = datetime.strptime(match[4], "%d %b %Y %H:%M:%S %z")
        else:
            stamp = datetime.strptime(f"{year or datetime.now().year} {match[5]}", "%Y %b %d %H:%M:%S")
    except ValueError:
        return None
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def time_of(flat):
    """The time an entry gives for itself: a usual key first, then any key that reads like one."""
    found = pick(flat, TIME_KEYS)
    if found is not None and parse_time(found):
        return found
    for key, value in sorted(flat.items(), key=lambda kv: kv[0].count(".")):
        if re.search(r"(?:_at|At|_on|time|Time|_ts|date|Date|stamp)$", key.split(".")[-1]) and parse_time(value):
            return value
    return None


# ---------------------------------------------------------------- recognising objects

COMPONENT_KEYS = ("component", "service", "service_name", "servicename", "function_name", "logger", "task", "task_id", "job",
                  "job_name", "job_id", "cluster_name", "subscription", "subscription_id", "topic", "topic_id", "dag", "dag_id", "pipeline", "source", "module", "app", "container_name", "pod", "resource_type",
                  "entity", "table", "resource", "resource_name", "host", "hostname", "instance",
                  "node", "application", "process", "system")
MESSAGE_KEYS = ("message", "msg", "textpayload", "log", "summary", "description", "title", "error", "event", "detail", "text",
                "subject", "notes", "note", "release_notes", "statement", "ddl", "comment", "reason")
STATEMENT = re.compile(r"^\s*(?:ALTER|CREATE|DROP|GRANT|REVOKE|TRUNCATE|UPDATE|DELETE|INSERT|MERGE|RENAME)\b", re.I)
ACTION_KEYS = ("action", "methodname", "method", "operation", "event_type", "eventname", "verb", "change_type", "activity")
CHANGE_VERB = re.compile(r"\b(creat|updat|delet|set|patch|rotat|revok|disabl|enabl|deploy|releas|rollback|roll|upgrad|"
                         r"modif|chang|alter|drop|grant|remov|add|attach|detach|scal|resiz|migrat|renam|replac|insert|"
                         r"restart|expir|appl|edit|merg|push|bump|switch|regist|overwrit|writ|upload|install|reset|truncat|purg|promot|"
                         r"overrid|clos|clear|import|publish|provision|suspend|paus|resum|schedul|rebuil|resync|shrink|expand)\w*", re.I)
READ_VERB = re.compile(r"\b(?:get|list|read|view|query|select|login|logon|describe|head|fetch|download|search|access|"
                       r"authenticat|test|check|poll)\w*", re.I)
HINTS = [("ticket", r"past|prior|previous|histor|ticket|postmortem|post_mortem|known_issue|rca|inc-?\d+"),
         ("alert", r"alert|signal|alarm|trigger|page"),
         ("change", r"change|deploy|release|commit|audit|rollout|migration"),
         ("log", r"log|event|trace|stdout|stderr|output"),
         ("metric", r"metric|timeseries|measure|stats"),
         ("config", r"config|conf|settings|topology|lineage|dependenc|contract|schema|manifest")]


CHANGE_SECTION = re.compile(r"^(?:renamed|renames|moved|moves|dropped|removed|deprecated|retired)$", re.I)


def words(name):
    """RotateSecret -> 'Rotate Secret', set_iam_policy -> 'set iam policy'."""
    return re.sub(r"[_\-./]+", " ", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name)))


def hint_for(name):
    for kind, pattern in HINTS:
        if re.search(pattern, name, re.I):
            return kind
    return None


def flatten(value, prefix=""):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            out.update(flatten(item, f"{prefix}.{key}" if prefix else str(key)))
        return out
    if isinstance(value, list):
        if all(not isinstance(v, (dict, list)) for v in value):
            return {prefix: ", ".join(str(v) for v in value)}
        out = {}
        for i, item in enumerate(value):
            out.update(flatten(item, f"{prefix}.{i}"))
        return out
    return {prefix: value}


def pick(flat, names):
    """The value of the first of these keys that is present, shallowest first."""
    index = {}
    for key, value in sorted(flat.items(), key=lambda kv: kv[0].count(".")):
        index.setdefault(re.sub(r"[-\s]", "_", key.split(".")[-1].lower()), value)
        index.setdefault(re.sub(r"[-\s.]", "_", key.lower()), value)
    for name in names:
        if index.get(name) not in (None, ""):
            return index[name]
    return None


def classify(flat, hint):
    keys = {re.sub(r"[-\s]", "_", k.split(".")[-1].lower()) for k in flat}
    time = time_of(flat)
    action = pick(flat, ACTION_KEYS)
    changes = action and CHANGE_VERB.search(words(action)) and not READ_VERB.match(words(action))
    named = pick(flat, ("actor", "principalemail", "resource", "resource_name", "resourcename", "target", "object", "by", "user"))
    if keys & {"sha", "commit", "commit_id", "commit_sha", "commit_hash", "diff", "patch", "files_changed", "changed_files"}:
        return "change"
    if time and STATEMENT.match(str(pick(flat, ("statement", "ddl", "sql", "query", "command")) or "")):
        return "change"
    if keys & {"root_cause", "rca", "resolution", "postmortem", "resolved_at", "lessons"} or hint == "ticket":
        return "ticket"

    if keys & {"metric", "metric_name", "series"} and keys & {"value"} and time and not keys & {"threshold", "severity", "rule"}:
        return "metric"
    if keys & {"threshold", "alert", "alert_id", "alert_name", "alertname", "rule", "condition", "policy_name"} or hint == "alert":
        return "alert"
    if changes and time and (named or hint == "change"):
        return "change"
    if time and before_after(flat) and pick(flat, ("actor", "who", "user", "by", "changed_by", "applied_by", "author", "principal")):
        return "change"
    if hint == "change" and time and not (action and READ_VERB.match(words(action))):
        return "change"
    if keys & {"message", "msg", "textpayload", "jsonpayload", "protopayload", "level", "severity", "log_level"} or (
            hint == "log" and time and pick(flat, MESSAGE_KEYS)):
        return "log"
    return None


def describe(flat):
    """One readable line: the message first, then the remaining fields."""
    message = pick(flat, MESSAGE_KEYS)
    rest = [f"{k}={v}" for k, v in flat.items() if v not in (None, "") and str(v) != str(message)]
    return " ".join(([str(message)] if message else []) + rest)


def before_after(flat):
    """For entries that record a setting's old and new value: (setting, old, new)."""
    found = [pick(flat, names) for names in (("what", "flag", "setting", "parameter", "property", "key", "field", "variable", "limit", "name"),
                                             ("old", "old_value", "before", "previous", "previous_value", "from"),
                                             ("new", "new_value", "after", "to", "current_value"))]
    return tuple(str(x) for x in found) if all(x is not None and len(str(x)) <= 80 and "\n" not in str(x) for x in found) else None


def change_title(flat):
    """What was done, to what, by whom, using whichever of these the entry records."""
    said = pick(flat, MESSAGE_KEYS) or pick(flat, ("change", "changes"))
    moved = before_after(flat)
    pair = (pick(flat, ("from", "old", "previous")), pick(flat, ("to", "new", "current")))
    if pair[0] and pair[1] and not moved:
        # A catalog record of something being renamed reads as a sentence, not as two settings.
        said = f"{pair[0]} renamed to {pair[1]}"
    if moved:
        said = (f"{said}: " if said else "") + "{} went from {} to {}".format(*moved)
    method, verb = pick(flat, ("methodname", "method", "operation", "eventname")), pick(flat, ACTION_KEYS)
    action = " ".join(dict.fromkeys(str(x) for x in (method, verb) if x))
    given = [pick(flat, names) for names in (("role", "permission", "privilege"), ("member", "grantee", "subject"))]
    if action and any(given):
        action += " " + " for ".join(str(x) for x in given if x)
    target = pick(flat, ("resource", "resource_name", "resourcename", "target", "service", "component", "object", "name"))
    actor = pick(flat, ("actor", "principalemail", "principal", "author", "user", "changed_by", "by", "who", "applied_by"))
    parts = [action] if action else []
    parts += [f"on {target}" if action else str(target)] if target and str(target) not in str(said) else []
    title = " ".join(parts) + (": " if parts and said else "") + str(said or "")
    return ((title or describe(flat)) + (f" by {actor}" if actor and str(actor) not in title else ""))[:300]


def find_level(flat):
    raw = pick(flat, ("severity", "level", "log_level", "levelname", "loglevel"))
    return LEVELS.get(str(raw).upper()) if raw else None


def find_component(flat):
    kind = flat.get("resource.type")
    found = pick({k: v for k, v in flat.items() if not isinstance(v, (int, float))}, COMPONENT_KEYS)
    return str(found or kind) if (found or kind) else None


# ---------------------------------------------------------------- loading


class Loader:
    def __init__(self, root):
        self.store = Store(Path(root).resolve(), Redactor())
        self.mask = self.store.redactor.mask
        self.tables = {}

    def run(self):
        for folder, dirs, files in os.walk(self.store.root):
            if ".git" in dirs or ".git" in files or (folder.endswith(".git") and "HEAD" in files):
                self.git(Path(folder))
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.endswith(".git"))
            for name in sorted(files):
                path = Path(folder) / name
                if name == ".git" or path.is_symlink():
                    continue
                self.file(path, path.relative_to(self.store.root).as_posix())
        self.add_series()
        self.store.records.sort(key=lambda r: (r.time is None, r.time or 0, r.source))
        return self.store

    def add(self, kind, source, locator, text, **extra):
        self.store.records.append(Record(kind, source, locator, text, **extra))

    def git(self, path):
        name = path.relative_to(self.store.root).as_posix()
        try:
            history = gitread.commits(path)
        except (OSError, ValueError) as exc:
            self.store.skipped.append((name, f"git history unreadable: {self.mask(str(exc))}"))
            return
        self.store.repos.append(name)
        for sha, when, author, message, files, diff in history:
            root_commit = sha == history[-1][0]
            self.add("change", name, f"@{sha}", self.mask(f"{message}\n{diff}"),
                     time=datetime.fromtimestamp(when, timezone.utc),
                     fields={"ref": sha, "files": files, "message": self.mask(message),
                             "author": self.store.redactor.person(author), "initial": root_commit})

    def file(self, path, name):
        try:
            if path.stat().st_size > MAX_BYTES:
                return self.store.skipped.append((name, "larger than the 40 MB limit"))
            raw = path.read_bytes()
        except OSError as exc:
            return self.store.skipped.append((name, f"unreadable: {type(exc).__name__}"))
        if raw.startswith(b"SQLite format 3\0"):
            return self.database(path, name)
        text = decode(raw)
        if text is None:
            return self.store.skipped.append((name, "binary file of an unsupported type"))
        suffix = Path(name).suffix.lower()
        if text.strip() and text.strip() != "[]":
            self.text(name, text, suffix)
        elif suffix in (".json", ".jsonl", ".ndjson", ".csv", ".tsv", ".txt"):
            self.dataset(name, [])  # an empty delivery is a fact worth comparing with other days

    def text(self, name, text, suffix, base=""):
        """Recognise one text body. base prefixes locators for text embedded inside a JSON value."""
        hint = hint_for(name)
        if suffix in (".jsonl", ".ndjson") or (suffix not in CODE and _is_json_lines(text)):
            rows = []
            for number, line in enumerate(text.splitlines(), 1):
                try:
                    rows.append((f"{base}L{number}", json.loads(line)))
                except ValueError:
                    continue
            return self.rows(name, rows, hint)
        if suffix in (".csv", ".tsv"):
            return self.csv(name, text, "\t" if suffix == ".tsv" else ",", hint, base)
        if suffix in CODE:
            return self.add("code", name, base + "L1", self.mask(text))
        if re.search(r"^commit [0-9a-f]{7,40}\b", text, re.M) and re.search(r"^(?:Author|Date):", text, re.M):
            return self.git_log(name, text.splitlines(), base)
        if suffix in (".diff", ".patch"):
            files = [line[6:] for line in text.splitlines() if line.startswith(("+++ b/", "--- a/"))]
            stamp = re.search(r"^Date:\s*(.+)$", text, re.M)
            return self.add("change", name, base + "L1", self.mask(text), time=parse_time(stamp[1]) if stamp else None,
                            fields={"ref": name, "files": list(dict.fromkeys(files)), "message": self.mask(text.split("\n")[0])})
        if suffix not in (".log", ".md", ".rst"):
            try:
                value, lines = structured.parse(text, suffix)
                if isinstance(value, (dict, list)):
                    return self.walk(name, value, lines, "", hint, base)
            except (ValueError, KeyError, IndexError, RecursionError):
                pass
        lines = text.splitlines()
        stamped = sum(1 for line in lines if STAMP.match(line.lstrip("[ ")[:40]))
        if suffix == ".log" or (stamped >= 1 and stamped >= 0.3 * len([l for l in lines if l.strip()]) and suffix != ".md"):
            return self.log(name, lines, base)
        self.pasted(name, lines, base, hint)
        kind = "ticket" if hint == "ticket" else "alert" if hint == "alert" else "doc"
        stamp = re.search(r"^\W*(?:opened|date|created|started|detected|fired|time)\w*\W*[:|]\W*(.+)$", text, re.I | re.M)
        when = parse_time(stamp[1]) if stamp else (parse_time(text) if kind == "alert" else None)
        self.add(kind, name, base + (f"L1-L{len(lines)}" if len(lines) > 1 else "L1"), self.mask(text), time=when)

    def git_log(self, name, lines, base):
        """The text that `git log -p` prints, one change per commit."""
        starts = [i for i, l in enumerate(lines) if re.match(r"commit [0-9a-f]{7,40}\b", l)]
        for first, end in zip(starts, [*starts[1:], len(lines)]):
            while end > first + 1 and not lines[end - 1].strip():
                end -= 1
            body = lines[first:end]
            who = next((l[7:].strip() for l in body if l.startswith("Author:")), "")
            when = next((parse_time(l) for l in body if l.startswith("Date:")), None)
            said = "\n".join(l.strip() for l in body if l.startswith("    ")).strip()
            files = [l[6:] for l in body if l.startswith(("+++ b/", "--- a/"))]
            self.add("change", name, f"{base}L{first + 1}-L{end}", self.mask("\n".join(body)), time=when,
                     fields={"ref": body[0].split()[1], "files": list(dict.fromkeys(files)), "message": self.mask(said),
                             "author": self.store.redactor.person(re.sub(r"\s*<.*", "", who))})

    def pasted(self, name, lines, base, hint):
        """Logs, diffs and tables that someone pasted into a page."""
        block = []
        for number, line in enumerate([*lines, "```"], 1):
            if line.lstrip().startswith("```") or number > len(lines):
                body = [l for _, l in block]
                if any(STAMP.match(l.lstrip("[ ")) for l in body):
                    self.log(name, body, base, block[0][0] - 1)
                block = []
            elif block or lines[number - 2].lstrip().startswith("```") and number > 1:
                block.append((number, line))
        table = [(i, [c.strip() for c in l.strip().strip("|").split("|")]) for i, l in enumerate(lines, 1) if l.strip().startswith("|")]
        if len(table) > 2 and hint in ("change", "log", "metric"):
            keys = [k.lower().replace(" ", "_") for k in table[0][1]]
            for number, cells in table[1:]:
                row = {k: structured.scalar(v) for k, v in zip(keys, cells)}
                if len(cells) == len(keys) and time_of(flatten(row)):
                    self.object(name, f"{base}L{number}", row, hint)

    def log(self, name, lines, base, offset=0):
        blocks = []
        for number, line in enumerate(lines, 1 + offset):
            starts = STAMP.search(line[:60]) or re.match(r"\W*(" + "|".join(LEVELS) + r")\b", line)
            if starts or not blocks:
                if line.strip():
                    blocks.append([number, number, [line]])
            elif line.strip():
                blocks[-1][1] = number
                blocks[-1][2].append(line)
        year = next((t.year for t in (parse_time(l) for l in lines[:5]) if t), None)
        followed = {}
        for _, _, body in blocks:
            word, rest = bare_word(body[0])
            followed.setdefault(word, set()).add(re.sub(r"\d+", "#", rest)[:40])
        for first, last, body in blocks:
            level, component = log_header(body[0])
            if component and component == bare_word(body[0])[0] and len(followed[component]) < 2 and len(blocks) > 1:
                component = None  # a word that always starts the same sentence is part of the sentence
            component = component or place_of(name)
            text = self.mask("\n".join(body))
            self.add("log", name, base + (f"L{first}-L{last}" if last > first else f"L{first}"), text,
                     time=parse_time(body[0], year), level=level, component=component)

    def csv(self, name, text, delimiter, hint, base):
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
        rows, before = [], reader.line_num
        for row in reader:
            rows.append((f"{base}L{before + 2 if not rows else before + 1}",
                         {k: structured.scalar(v) if isinstance(v, str) else v for k, v in row.items() if k}))
            before = reader.line_num
        if rows and self.wide_metrics(name, rows):
            return
        if not rows:
            return self.dataset(name, [])
        self.rows(name, rows, hint)

    def wide_metrics(self, name, rows):
        """time, a, b, c -> one series per numeric column."""
        keys = list(rows[0][1])
        clock = next((k for k in keys if k.lower() in TIME_KEYS and parse_time(rows[0][1][k])), None)
        others = [k for k in keys if k != clock]
        if not clock or not others or len({r[clock] for _, r in rows}) < len(rows) or "value" in map(str.lower, keys):
            return False
        numeric = [k for k in others if all(isinstance(r[k], (int, float)) or r[k] is None for _, r in rows)]
        if len(numeric) < len(others):
            return False
        for locator, row in rows:
            for key in numeric:
                if row[key] is not None:
                    self.metric(name, locator, parse_time(row[clock]), Path(name).stem, key, row[key], str(row))
        return True

    def metric(self, source, locator, when, entity, metric, value, text):
        self.add("metric", source, locator, self.mask(text), time=when, component=entity,
                 fields={"series": f"{entity} {metric}".strip(), "entity": entity, "metric": metric, "value": float(value)})

    def rows(self, name, rows, hint):
        """Objects from JSON lines or CSV: either events, or a data file to profile."""
        if not rows:
            return
        sample = [flatten(r) for _, r in rows[:20] if isinstance(r, dict)]
        kinds = [classify(f, hint) for f in sample]
        if sample and sum(k is not None for k in kinds) >= len(kinds) / 2:
            for locator, value in rows:
                if isinstance(value, dict):
                    self.object(name, locator, value, hint)
        elif sample:
            self.dataset(name, [(loc, r) for loc, r in rows if isinstance(r, dict)])

    def object(self, name, locator, value, hint):
        """Add one object as a record if it is recognisable. Says whether it was."""
        flat = flatten(value)
        kind = classify(flat, hint)
        if kind is None:
            return False
        when = parse_time(time_of(flat))
        text = self.mask(json.dumps(value, ensure_ascii=False))
        if kind == "metric":
            number = pick(flat, ("value",))
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                self.metric(name, locator, when, str(find_component(flat) or ""),
                            str(pick(flat, ("metric", "metric_name", "series"))), number, text)
                return True
            kind = "log"
        safe = flatten(json.loads(text)) if _still_json(text) else {k: self.mask(str(v)) for k, v in flat.items()}
        fields = dict(safe)
        if kind == "change":
            files = pick(safe, ("files", "files_changed", "changed_files", "file", "path", "paths"))
            diff = str(pick(safe, ("diff", "patch")) or "")
            listed = re.split(r",\s*", str(files)) if files else []
            listed += [l[6:] for l in diff.splitlines() if l.startswith(("+++ b/", "--- a/"))]
            listed += [str(v) for k, v in safe.items() if re.search(r"files?\w*\.\d+(\.(path|name|file\w*))?$", k)]
            fields = {**safe, "files": list(dict.fromkeys(listed)), "message": change_title(safe),
                      "ref": str(pick(safe, ("sha", "commit_sha", "commit_hash", "commit", "commit_id", "id", "change_id", "number", "change_number",
                                          "iid", "pr_number", "pull_request", "merge_request", "ticket"))
                                 or pick(safe, ("version", "revision", "release", "build")) or pick(safe, ("methodname", "operation"))
                                 or pick(safe, ACTION_KEYS) or locator)}
        said = describe(safe)
        if kind == "change" and diff:
            said = describe({k: v for k, v in safe.items() if str(v) != diff}) + "\n" + diff  # each diff line on its own line
        self.add(kind, name, locator, said, time=when, level=find_level(flat),
                 component=self.mask(find_component(flat) or "") or None, fields=fields)
        return True

    def walk(self, name, value, lines, pointer, hint, base=""):
        """Descend into a parsed document, picking out records and leaving the rest as configuration."""
        def where(p):
            return base + (f"L{lines[p]}" if lines and p in lines else f"#{p}")

        if isinstance(value, dict):
            flat = flatten(value)
            shallow = {k: v for k, v in value.items() if not isinstance(v, (dict, list))}
            has_records = any(isinstance(v, list) and v and isinstance(v[0], dict) and len(flatten(v[0])) > 1
                              or isinstance(v, dict) and hint_for(k) in ("alert", "log", "change", "ticket", "metric")
                              for k, v in value.items())
            if not has_records and hint != "config" and len(flat) > 1 and self.object(name, where(pointer), value, hint):
                return
            if has_records and shallow and pointer == "" and pick(shallow, MESSAGE_KEYS + ("severity",)):
                self.object(name, where(pointer), shallow, hint or "alert")
            for key, item in value.items():
                # A catalog section called "renamed" or "dropped" holds records of a change, not settings.
                named_change = CHANGE_SECTION.match(str(key))
                self.walk(name, item, lines, f"{pointer}/{key}", hint_for(key) or ("change" if named_change else hint), base)
        elif isinstance(value, list):
            objects = [(where(f"{pointer}/{i}"), v) for i, v in enumerate(value) if isinstance(v, dict)]
            if len(objects) >= 5 and not any(classify(flatten(v), hint) for _, v in objects[:20]):
                self.dataset(f"{name}#{pointer}" if pointer else name, objects)
                if hint != "config":
                    return
            for i, item in enumerate(value):
                self.walk(name, item, lines, f"{pointer}/{i}", hint, base)
        elif isinstance(value, str) and (value.count("\n") >= 1 or hint == "log" and STAMP.search(value[:60])):
            key = pointer.rsplit("/", 1)[-1]
            embedded = f"{where(pointer)}:"
            suffix = Path(key).suffix.lower()
            if hint == "log" and suffix not in CODE:
                self.log(name, value.splitlines(), embedded)
            else:
                self.text(f"{name}", value, suffix or ".md" if "." in key else ".txt", embedded)
        elif value is not None:
            key = structured.dotted(pointer)
            text = self.mask(f"{key} = {value}")
            self.add("config", name, where(pointer), text, fields={"key": key, "value": text.split(" = ", 1)[-1]})

    # ------------------------------------------------------------ data files and tables

    def dataset(self, name, rows):
        columns, total = {}, len(rows)
        flat_rows = [flatten(r) for _, r in rows]
        for (locator, _), row in zip(rows, flat_rows):
            for key, value in row.items():
                col = columns.setdefault(key, Column(first_line=locator))
                if value is None or value == "":
                    col.nulls += 1
                else:
                    col.kinds.add(type(value).__name__.replace("int", "number").replace("float", "number"))
        for key, col in columns.items():
            col.nulls += total - sum(key in r for r in flat_rows)
        stats = {"rows": total, **column_stats(columns, flat_rows)}
        found = re.search(r"\d{4}-?\d{2}-?\d{2}", name)
        if not rows and not found:
            return
        self.store.datasets.append(Dataset(name, re.sub(r"\d{4}-?\d{2}-?\d{2}([T_-]?\d{2,6})?", "<date>", name),
                                           found[0] if found else None, total, columns, stats, column_forms(columns, flat_rows)))

    def database(self, path, name):
        try:
            db = open_readonly(path)
            tables = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            for table in tables:
                self.table(db, name, table)
            db.close()
        except sqlite3.Error as exc:
            self.store.skipped.append((name, f"database unreadable: {exc}"))

    def table(self, db, name, table):
        quoted = '"' + table.replace('"', '""') + '"'
        columns = [r[1] for r in db.execute(f"PRAGMA table_info({quoted})")]
        self.add("config", name, f"sql:SELECT COUNT(*) AS rows FROM {quoted}", f"table {table} has columns {', '.join(columns)}",
                 fields={"key": f"tables.{table}.columns", "value": ", ".join(columns)})
        sample = db.execute(f"SELECT * FROM {quoted} LIMIT 200").fetchall()
        if not sample:
            return
        days = {}
        for i, col in enumerate(columns):
            if all(isinstance(r[i], str) and re.match(r"\d{4}-\d{2}-\d{2}", r[i]) for r in sample if r[i] is not None) and any(
                    r[i] for r in sample):
                days[col] = db.execute(f'SELECT COUNT(DISTINCT substr("{col}",1,10)) FROM {quoted}').fetchone()[0]
        if not days:
            return
        plain = [c for c in days if all(len(str(r[columns.index(c)] or "")) <= 10 for r in sample)]
        day = min(plain or days, key=lambda c: days[c])
        for i, col in enumerate(columns):
            q = '"' + col.replace('"', '""') + '"'
            values = [r[i] for r in sample if r[i] is not None]
            wanted = [("null_rate", f"AVG({q} IS NULL)")]
            if values and all(isinstance(v, (int, float)) for v in values):
                wanted.append(("average", f"AVG({q})"))
            elif values and len(set(values)) >= 0.95 * len(values) and len(values) > 20:
                wanted.append(("duplicate_rate", f"1.0 - COUNT(DISTINCT {q}) * 1.0 / COUNT({q})"))
            elif values and col != day:
                top = db.execute(f"SELECT {q}, COUNT(*) c FROM {quoted} WHERE {q} IS NOT NULL GROUP BY 1 ORDER BY c DESC LIMIT 13").fetchall()
                if len(top) <= 12:
                    for v, _ in top:
                        literal = str(v).replace("'", "''")
                        wanted.append((f"share where {v}", f"AVG({q} = '{literal}')"))
            for metric, expression in wanted:
                self.table_series(db, name, table, quoted, day, f"{table}.{col}", metric, expression)
        self.table_series(db, name, table, quoted, day, table, "row_count", "COUNT(*)")

    def table_series(self, db, name, table, quoted, day, entity, metric, expression):
        rows = db.execute(f'SELECT substr("{day}",1,10) d, {expression} FROM {quoted} GROUP BY d ORDER BY d').fetchall()
        points = []
        for period, value in rows[-120:]:
            if period and value is not None and parse_time(period):
                sql = f"SELECT {expression} AS \"{metric}\" FROM {quoted} WHERE substr(\"{day}\",1,10) = '{period}'"
                points.append(Point(parse_time(period) + timedelta(days=1), float(value), name, f"sql:{sql}"))
        self.store.series.append(Series(self.mask(f"{entity} {metric}"), entity, metric, points))

    def add_forms(self, groups):
        """Follow how a column is written from day to day, for columns that are written one way on at least one day."""
        by_group = {}
        for d in self.store.datasets:
            by_group.setdefault(d.group, []).append(d)
        for group, files in by_group.items():
            usual = {(c, f) for d in files for c, forms in d.forms.items() for f, share in forms.items() if share >= 0.9}
            if len({f for _, f in usual}) and len(files) > 3:
                for d in files:
                    when = parse_time(re.sub(r"^(\d{4})-?(\d{2})-?(\d{2})$", r"\1-\2-\3", d.period)) if d.period else None
                    for column, f in sorted(usual) if when else ():
                        if column in d.forms:
                            what = f"share written like {f}"
                            groups.setdefault((f"{group} {column} {what}", f"{group} {column}", what), []).append(
                                Point(when + timedelta(days=1), d.forms[column].get(f, 0.0), d.source, f"stats:{column} {what}"))

    def add_series(self):
        groups = {}
        for r in self.store.records:
            if r.kind == "metric" and r.time:
                groups.setdefault((r.fields["series"], r.fields["entity"], r.fields["metric"]), []).append(
                    Point(r.time, r.fields["value"], r.source, r.locator))
        shares = {}
        for d in self.store.datasets:
            shares.setdefault(d.group, set()).update(m for m in d.stats if " share where " in m)
        for d in self.store.datasets:
            when = parse_time(re.sub(r"^(\d{4})-?(\d{2})-?(\d{2})$", r"\1-\2-\3", d.period)) if d.period else None
            if when:
                # A value that is absent from one day's file has a share of zero on that day.
                absent = {m: 0.0 for m in shares[d.group] - set(d.stats) if m.split(" share where ")[0] in d.columns}
                for metric, value in {**d.stats, **absent}.items():
                    entity, _, what = metric.partition(" ") if " share where " in metric else metric.rpartition(" ")
                    groups.setdefault((f"{d.group} {metric}", d.group + (f" {entity}" if entity else ""), what), []).append(
                        Point(when + timedelta(days=1), value, d.source, "stats:" + metric))
        self.add_forms(groups)
        for (name, entity, metric), points in groups.items():
            self.store.series.append(Series(name, entity, metric, sorted(points, key=lambda p: p.time)))


def form(value):
    """How a value is written, with every digit as 9 and every letter as x: 2026-01-31 is 9999-99-99."""
    return re.sub(r"[A-Za-z]", "x", re.sub(r"\d", "9", str(value)[:40]))


def column_forms(columns, rows):
    """For each column of many different texts, the share of values written in each form."""
    out = {}
    for key in columns:
        values = [r[key] for r in rows if isinstance(r.get(key), str) and r[key]]
        if len(values) > 20 and len(set(values)) > 12:
            forms = Counter(map(form, values))
            if len(forms) <= 50:
                out[key] = {f: round(n / len(values), 5) for f, n in forms.items()}
    return out


def column_stats(columns, rows):
    """Summary numbers for a data file, by column, so that daily files can be compared."""
    out = {}
    for key, col in columns.items():
        out[f"{key} null_rate"] = round(col.nulls / len(rows), 5)
        values = [r[key] for r in rows if r.get(key) not in (None, "")]
        numbers = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if values and len(numbers) == len(values):
            out[f"{key} average"] = round(statistics.fmean(numbers), 5)
        elif len(values) > 20 and len(set(map(str, values))) >= 0.3 * len(values):
            out[f"{key} duplicate_rate"] = round(1 - len(set(map(str, values))) / len(values), 5)
        elif len(values) > 20 and len(set(map(str, values))) <= 12:
            for value, count in Counter(map(str, values)).items():
                out[f"{key} share where {value[:40]}"] = round(count / len(values), 5)
    return out


def open_readonly(path):
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro&immutable=1", uri=True)


def decode(raw):
    for bom, codec in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if raw.startswith(bom):
            return raw.decode(codec, "replace")
    if b"\0" in raw[:4096]:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
        odd = sum(c < " " and c not in "\r\n\t\x1b" for c in text[:4096])
        return None if odd > len(text[:4096]) * 0.02 else text


def _is_json_lines(text):
    head = [l for l in text.splitlines()[:5] if l.strip()]
    if len(head) < 2:
        return False
    try:
        return all(isinstance(json.loads(l), dict) for l in head)
    except ValueError:
        return False


def _still_json(text):
    try:
        return isinstance(json.loads(text), dict)
    except ValueError:
        return False


GENERIC = re.compile(r"^(?:logs?|app|application|server|output|std(?:out|err)|jobs?|main|errors?|access|system|messages?|console|run|runs|"
                     r"events?|entries|worker|data|evidence|service|scheduler|incident|readme|notes?|current|latest|history|"
                     r"[\d_.\-]+)$", re.I)


def place_of(name):
    """The component a log file belongs to, judged by its name or else its folder."""
    parts = [re.sub(r"\.\w+$", "", p) for p in name.split("#")[0].split("/")]
    for part in reversed(parts):
        plain = re.sub(r"[_.-]?\d{4}-?\d{2}-?\d{2}.*$", "", part)
        if plain and not GENERIC.match(plain):
            return plain
    return None


def bare_word(line):
    """The first word of the message and what follows it, when that word is plain lower case."""
    body = STAMP.sub(" ", line, count=1)
    match = re.match(r"[\W_]*(?:(?:" + "|".join(LEVELS) + r")\b[\W_]*)?([a-z][a-z]+)\s+([A-Za-z].*)", body)
    return (match[1], match[2]) if match else (None, "")


def log_header(line):
    """Level and component from the usual log line shapes."""
    body = re.sub(r"[\[({]\s*[\])}]", " ", STAMP.sub(" ", line, count=1))
    found = re.search(r"(?<![\w-])(" + "|".join(sorted(LEVELS, key=len, reverse=True)) + r")(?![\w-])", body[:80]) or re.search(
        r"(?i)(?:\[\s*|\blevel=\"?)(trace|debug|info|notice|warn|warning|error|critical|fatal)\b\"?\s*\]?", body[:80])
    level = LEVELS[found[1].upper()] if found else None
    around = body[:found.start()] + " " + body[found.end():] if found else body
    around = re.sub(r"\[?\b(run|pid|tid|thread|trace)[=:][^\s\]]*\]?|\[\d+\]", " ", around)
    around = re.sub(r"\[(?:main|[\w.-]*(?:thread|worker|consumer|pool|exec|executor|dispatcher)[\w.-]*-\d+)\]|\{[\w.]+:\d+\}", " ", around, flags=re.I)
    around = re.sub(r"[\[({]\s*[\])}]", " ", around)
    named = re.search(r"\b(?:task_id|task|job|service|component|logger|dag_id)[=:]\s*\"?([\w./-]+)", around)
    token = named or re.match(r"[\s\[\]({|:,.\-]*([A-Za-z][\w./-]*[A-Za-z0-9_])[\])}]?(?=\s*[:|\-\]]|\s)", around)
    component = token[1] if token else None
    if component and re.fullmatch(r"(?:[a-z]\w*\.)+[A-Z]\w*", component):  # com.example.OrderSink, or c.e.OrderSink
        component = component.rpartition(".")[2]
    if component and not named and not re.search(r"[_\-./\d]", component):
        after = around[token.end():].lstrip()
        # A bare English word is a component only if punctuation sets it apart, as in "loader - text" or "[loader]".
        if not (after[:1] in ("-", ":", "|", "]") or around.lstrip()[:1] in "[({"):
            component = None if component[0].isupper() else component
    return level, component


# ---------------------------------------------------------------- fetching a citation again


def resolve(store, source, locator):
    """Read the cited text again from the original evidence. Raises if it is not there."""
    mask = store.redactor.mask
    source_file = source.split("#")[0]
    path = (store.root / source_file).resolve()
    if path != store.root and store.root not in path.parents:
        raise ValueError("citation points outside the evidence folder")
    if locator.startswith("@"):
        _, _, _, message, _, diff = gitread.commit(path, locator[1:])
        return mask(f"{message}\n{diff}")
    if locator.startswith("sql:"):
        sql = locator[4:]
        if not re.match(r"SELECT\s", sql) or ";" in sql:
            raise ValueError("only a single SELECT can be cited")
        db = open_readonly(path)
        try:
            cur = db.execute(sql)
            return mask(", ".join(f"{c[0]}={v}" for c, v in zip(cur.description, cur.fetchone())))
        finally:
            db.close()
    if locator.startswith("stats:"):
        loader = Loader(store.root)
        loader.file(path, source_file)
        found = next(d for d in loader.store.datasets if d.source == source)
        column, written, how = locator[6:].partition(" share written like ")
        if written:
            return f"{locator[6:]}={found.forms.get(column, {}).get(how, 0.0)}"
        column, share, _ = locator[6:].partition(" share where ")
        return f"{locator[6:]}={found.stats[locator[6:]] if not share or locator[6:] in found.stats or column not in found.columns else 0.0}"
    text = decode(path.read_bytes())
    head, _, inner = locator.partition(":")
    if head.startswith("#"):
        value = structured.at(json.loads(text) if path.suffix != ".jsonl" else None, head[1:])
        if inner:
            return mask(_lines(value, inner))
        return mask(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
    return mask(_lines(text, inner or head))


def _lines(text, locator):
    first, _, last = locator.partition("-")
    first, last = int(first[1:]), int((last or first)[1:])
    lines = text.splitlines()
    if last > len(lines):
        raise ValueError("citation is past the end of the file")
    return "\n".join(lines[first - 1:last])


def load(root):
    return Loader(root).run()
