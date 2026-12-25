"""Hypotheses, the tests that support or refute them, the verdict, severity and confidence.

Every rule here is about kinds of evidence (timing, dependency, shared identifiers), never about a
particular incident. Points and vocabulary live in knowledge.json.
"""
import json
import ipaddress
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .anomaly import SUCCESS, Finder, clean_message, close, fmt
from .evidence import ACTION_KEYS, STAMP, TIME_KEYS, Record, before_after, find_component, parse_time, pick
from .graph import section_of, short

KNOW = json.loads((Path(__file__).parent / "knowledge.json").read_text("utf-8"))
W, LIMITS = KNOW["weights"], KNOW["limits"]
DOMAINS = {k: [re.compile(r"(?<![A-Za-z0-9])(?:" + t + r")(?![A-Za-z0-9])", re.I) for t in v["terms"]] for k, v in KNOW["domains"].items()}
PLANNED = re.compile(r"(?<![a-z])(?:" + KNOW["planned_words"] + ")", re.I)
OUTSIDE = re.compile(r"(?<![A-Za-z0-9])(?:" + KNOW["outside_words"] + r")(?![A-Za-z0-9])", re.I)
MECHANISMS = {k: re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(v) + r")(?![A-Za-z0-9])", re.I) for k, v in KNOW["mechanisms"].items()}
INSTRUCTIONS = [re.compile(p, re.I | re.S) for p in KNOW["instruction_patterns"]]
COMMON = set("the and for with from that this was were not are has have but when after before into over than then error errors "
             "failed failure info warn warning task run date time index file line true false null none select where message "
             "status name value type data log logs diff mode detail user users rows row http https www com example json text "
             "import return self def class git new old add added remove removed change changed update updated set get id "
             "main version start started finished succeeded request requests alert timestamp severity resource repo src app "
             "workspace lib usual appeared disappeared logged similar times period count".split())


@dataclass
class Test:
    name: str
    outcome: str  # supports, refutes, unknown
    points: float
    finding: str
    cites: list = field(default_factory=list)


@dataclass
class Candidate:
    kind: str  # change, source_change, condition
    ref: str
    title: str
    time: object
    text: str
    nodes: set
    cites: list
    record: object = None
    anomaly: object = None
    files: list = field(default_factory=list)
    tests: list = field(default_factory=list)
    shared: list = field(default_factory=list)
    probability: float = 0.0

    @property
    def score(self):
        return sum(t.points for t in self.tests)

    @property
    def proven_score(self):
        """The score without a model's agreement. An opinion may count against a cause, but it is not evidence for one."""
        return min(self.score, sum(t.points for t in self.tests if t.name != "model opinion"))


# ---------------------------------------------------------------- words and links


def tokens(text):
    """Identifiers and meaningful numbers in a text, lower-cased."""
    text = STAMP.sub(" ", text)
    out = set()
    for address, port in re.findall(r"\b(\d{1,3}(?:\.\d{1,3}){3})(?::(\d{2,5}))?\b", text):
        out |= {address} | ({f"#{port}"} if port else set())
    for key, value in re.findall(r"([A-Za-z_][\w.]*)\s*[=:]\s*\"?(-?\d+(?:\.\d+)?)\b", text):
        out.add(f"{key.split('.')[-1].lower()}={float(value):g}")
    for word in re.findall(r"[A-Za-z_][\w]*(?:[.\-:@/][\w]+)*", text):
        low = word.lower().strip("_")
        parts = [low, *re.split(r"[.:@/]", low)]
        out.update(p for p in parts if len(p) >= 3 and p not in COMMON and not re.fullmatch(r"[0-9a-f]{7,}|[a-z]?\d+", p))
    out.update(f"#{float(n):g}" for n in re.findall(r"(?<![\w.\-:/])\d{3,}(?:\.\d+)?(?![\w\-:/])", text)
               if not re.fullmatch(r"(?:19|20)\d\d", n))
    return out


def changed_lines(text):
    """The added and removed lines of a diff, without its file headers. An SQL comment also starts with two dashes."""
    lines = text.splitlines()
    header = {k for i, (a, b) in enumerate(zip(lines, lines[1:])) if a.startswith("--- ") and b.startswith("+++ ") for k in (i, i + 1)}
    return [l for i, l in enumerate(lines) if l[:1] in ("+", "-") and i not in header]


def moved_tokens(text):
    """Tokens a diff adds or removes, ignoring those on both sides."""
    lines = changed_lines(text)
    plus = tokens("\n".join(l[1:] for l in lines if l[0] == "+"))
    minus = tokens("\n".join(l[1:] for l in lines if l[0] == "-"))
    return plus ^ minus, plus | minus


class Case:
    """Everything known about one incident, with helpers that relate its parts."""

    def __init__(self, store, graph, signal, anomalies):
        self.store, self.graph, self.signal, self.anomalies = store, graph, signal, anomalies
        self.finder = Finder(store, signal)
        self.components = {r.component for r in store.of("log") if r.component}
        self.components |= {x.entity for x in store.series if re.fullmatch(r"[A-Za-z][\w-]+", x.entity)} | ({signal.entity} if signal.entity else set())
        self.known = {n for n in graph.nodes | self.components | set(graph.sections.values()) if n}
        self.signal_nodes = self.nodes_in(" ".join(filter(None, [signal.entity, signal.text]))) | (
            {self.node_of(signal.entity)} if signal.entity else set())
        self.signal_nodes.discard(None)
        self.origins = self._origins()
        self.onset, self.healthy_until = self._window()
        self.readings = {}
        self._document_frequency()

    def node_of(self, name):
        if not name:
            return None
        lookup = {k.lower(): k for k in self.known}
        plain = {}
        for k in sorted(self.graph.nodes) + sorted(self.known):
            plain.setdefault(re.sub(r"[-_\s]", "", k.lower()), k)  # trackingSink, tracking-sink and tracking_sink are one
        if "<date>" in name:  # a column of a daily file belongs to that file
            name = name.split(" ")[0]
        probe = name.lower()
        while probe:
            if probe in lookup and (lookup[probe] in self.graph.nodes or re.sub(r"[-_\s]", "", probe) not in plain):
                return lookup[probe]
            if re.sub(r"[-_\s]", "", probe) in plain:
                return plain[re.sub(r"[-_\s]", "", probe)]
            probe = probe.rpartition(".")[0]
        return name

    def owner(self, record):
        return self.graph.owner(record.source, section_of(record.fields["key"])[0], self.graph.nodes | self.components)

    def nodes_in(self, text):
        found = self.graph.named_in(text)
        low = text.lower()
        found |= {c for c in self.components if len(c) > 3 and c.lower() in low
                  and re.search(r"(?<![\w-])" + re.escape(c) + r"(?![\w-])", text, re.I)}
        return found

    def related(self, node, targets):
        """Distance from node down to the nearest target, or None if nothing connects them."""
        if node in targets:
            return 0
        reach = self.graph.downstream(node)
        return min((reach[t] for t in targets if t in reach), default=None)

    def place(self, a):
        """The step or table an anomaly belongs to. Cloud logs often carry only a resource type, so fall back on
        whatever the message itself names."""
        node = self.node_of(a.entity)
        if node in self.graph.nodes:
            return node
        named = self.graph.named_in(a.text)
        first = sorted(n for n in named if not set(self.graph.upstream(n)) & (named - {n}))
        return first[0] if first else node

    def relevant(self, a):
        """False only when the evidence shows that the anomaly has nothing to do with the alert."""
        node = self.place(a)
        return node is None or node not in self.graph.nodes or self.connected(node)

    def _origins(self):
        """Abnormal places with nothing abnormal upstream of them: where the trouble enters."""
        solid = [a for a in self.anomalies if a.kind in ("error", "warning", "late", "metric", "shape") and a.entity]
        near = [a for a in solid if self.relevant(a)]
        solid = near or solid
        places = {self.place(a) for a in solid}
        first = {p for p in places if not (set(self.graph.upstream(p)) & (places - {p}))}
        return first or places or set(self.signal_nodes)

    def connected(self, node):
        if not self.signal_nodes or node is None:
            return True
        if node in self.signal_nodes:
            return True
        around = set(self.graph.upstream(node)) | set(self.graph.downstream(node))
        return bool(around & self.signal_nodes)

    def at_origin(self, a):
        return a.entity is None or self.place(a) in self.origins

    def at_origin_or_feeds(self, a):
        return self.at_origin(a) or self.related(self.place(a), self.origins) is not None

    def _window(self):
        first = [a for a in self.anomalies if a.kind in ("error", "warning", "late", "metric", "shape") and self.at_origin(a)]
        exact = [a.time for a in first if a.exact_time]
        onset = min(exact, default=self.signal.time or min((a.time for a in first), default=None))
        healthy = [a.healthy_until for a in first if a.healthy_until and a.healthy_until < onset] if onset else []
        measured = self.measured()
        if not first and measured:
            healthy.append(measured["last_good"].time)
        return onset, max(healthy, default=None)

    def measured(self):
        """The signal's own number compared with its history."""
        s = self.signal
        if not s.entity and not s.metric:
            return None
        entity, metric = (s.entity or "").lower(), (s.metric or "").lower()
        best = [x for x in self.store.series if entity and x.entity.lower() == entity and (not metric or x.metric.lower() == metric)]
        best = best or [x for x in self.store.series if metric and x.metric.lower() == metric and (not entity or entity in x.name.lower())]
        done = [m for m in map(self.finder.measure, best) if m]
        return min(done, key=lambda m: m["current"].locator[:4] in ("sql:", "stat"), default=None)

    def back_to_normal(self, m):
        """A later reading of the same number that is within its usual range."""
        after = [p for p in m["series"].points if p.time > m["current"].time]
        good = [p for p in after if not self.finder.differs(m["series"].metric, p.value, [m["low"], m["usual"], m["high"]])]
        return good[-1] if good and good[-1] is after[-1] else None

    def normal_between(self, node, when):
        """A step from this node down to the trouble that was measured after the change and looked as usual."""
        for target in sorted(self.origins):
            steps = [node] + [b for _, b in self.graph.path(node, target) or []]
            for step in steps[:-1]:
                if step not in self.readings:
                    made = {step} | set(self.graph.children.get(step, ()))  # what a step writes shows how the step did
                    made -= self.origins | {n for o in self.origins for n in self.graph.downstream(o)}
                    done = [self.finder.measure(x) for x in self.store.series if self.node_of(x.entity) in made]
                    done = [m for m in done if m]
                    self.readings[step] = done[0] if done and not any(m["odd"] and not m["seasonal"] for m in done) else None
                m = self.readings[step]
                if m and when and m["current"].time > when:
                    return step, m
        return None

    def survived(self, word):
        """An earlier period in which the same outside trouble was logged and the work still finished."""
        if not hasattr(self, "_survived"):
            self._survived = {}
        if word not in self._survived:
            f, hit = self.finder, None
            for r in f.logs:
                if self.healthy_until and r.time <= self.healthy_until and self.node_of(r.component) in self.origins and \
                        re.search(r"(?<![A-Za-z0-9])" + re.escape(word) + r"(?![A-Za-z0-9])", r.text, re.I) and any(
                        o.component == r.component and o.time > r.time and f.bucket(o.time) == f.bucket(r.time)
                        and SUCCESS.search(o.text) and not f.abnormal(o) for o in f.logs):
                    hit = r
            self._survived[word] = hit
        return self._survived[word]

    def fed_as_usual(self):
        """The last time the alerting table's own writer finished, if that was on schedule and nothing above it failed."""
        late = re.search(r"\b(?:stale|freshness|fresh|overdue|late|delayed|no data|not (?:been |being )?(?:updated|refreshed|loaded|arrived)|"
                         r"missing|age|hours since|behind)\b", f"{self.signal.text} {self.signal.metric or ''}".replace("_", " "), re.I)
        if not late or not self.signal.entity or not self.signal.time:
            return None
        node = self.node_of(self.signal.entity)
        above = set(self.graph.upstream(node))
        if any(a.kind == "error" and self.place(a) in above | {node} for a in self.anomalies):
            return None
        for writer in sorted(self.graph.parents.get(node, ())):
            good = [r for r in self.store.of("log") if r.time and r.time <= self.signal.time and self.node_of(r.component) == writer
                    and SUCCESS.search(r.text) and not self.finder.abnormal(r)]
            days = sorted({r.time.date() for r in good})
            gaps = [(b - a).days for a, b in zip(days, days[1:])]
            if len(gaps) >= 3 and (self.signal.time.date() - days[-1]).days < max(sorted(gaps)[len(gaps) // 2], 1):
                return writer, good[-1]
        return None

    def _document_frequency(self):
        docs = {}
        for r in self.store.of("log"):
            docs.setdefault((r.component, re.sub(r"\d+", "#", r.text[:80])), r.text)
        texts = list(docs.values())[:4000] + [r.text for r in self.store.of("change", "config")]
        self.frequency = Counter(t for text in texts for t in tokens(text))
        self.documents = max(len(texts), 2)

    def weight(self, token):
        rarity = math.log(self.documents / min(self.frequency.get(token, 1), self.documents)) / math.log(self.documents)
        shape = 1.0 if re.search(r"[_=\-.@/:#\d]", token) else 0.55
        return max(rarity, 0) * shape

    def symptom_text(self):
        """What the failure says about itself where it enters the system."""
        parts = [f"{a.text} {a.summary}" for a in self.anomalies if a.kind != "alert" and a.kind != "missing" and self.at_origin(a)]
        if not parts:
            parts = [self.signal.text]
        if self.signal.threshold is not None:
            parts.append(f"limit={self.signal.threshold:g} {self.signal.threshold:g}")
        return " ".join(parts)


# ---------------------------------------------------------------- candidates


def config_owner(case, record, line):
    """Which component a changed configuration line belongs to."""
    match = re.match(r"[+-]\s*[\"']?([\w.-]+)[\"']?\s*[:=]\s*(.*)$", line)
    if not match:
        return set()
    key, value, out = match[1].split(".")[-1], match[2].strip(" ,\"'"), set()
    for r in case.store.of("config"):
        if short(case.store, r.source) not in record.fields.get("files", []):
            continue
        parent, leaf = section_of(r.fields["key"])
        if leaf == key and (line[0] == "-" or str(r.fields["value"]).strip("\"'") in (value, value.split("#")[0].strip(" \"'"))):
            out.add(case.owner(r))
            siblings = [s for s in case.store.of("config") if s.source == r.source and section_of(s.fields["key"])[0] == parent]
            out |= {str(s.fields["value"]) for s in siblings if str(s.fields["value"]) in case.known}
            if not out - {None, ""} and not parent:  # a setting at the top of a file counts for the few components the file sets up
                declared = case.graph.declared_in(r.source, case.graph.nodes | case.components)
                out |= declared if len(declared) <= 3 else set()
    return out - {None}


def nodes_of_change(case, r):
    nodes = set()
    lines = changed_lines(r.text)
    key_of = lambda l: re.split(r"[:=]", l[1:], maxsplit=1)[0].strip(" \"'")
    added = {key_of(l) for l in lines if l[0] == "+"}
    for name in r.fields.get("files", []):
        if name in case.known:
            nodes.add(name)
        parts = {re.sub(r"[-_]", "", p.lower()) for p in re.split(r"[/.]", name)}
        nodes |= {c for c in case.components if re.sub(r"[-_]", "", c.lower()) in parts}
    config_files = {short(case.store, c.source) for c in case.store.of("config")}
    if set(r.fields.get("files", [])) & config_files:
        for line in lines:
            if line[0] == "+" or key_of(line) not in added:
                nodes |= config_owner(case, r, line)
    if not r.fields.get("files"):
        nodes |= case.nodes_in(r.text)
        named = find_component({k: v for k, v in r.fields.items() if k not in ("ref", "message", "files")})
        if named:
            nodes.add(case.node_of(named))
        # A named resource such as a secret belongs to the component whose configuration refers to it.
        words = {t for t in tokens(r.text) if case.weight(t) > 0.4}
        for c in case.store.of("config"):
            if str(c.fields["value"]).lower() in words:
                nodes.add(case.owner(c))
    return {n for n in nodes if n}


LOG_CHANGE = re.compile(r"\b(?:deployed|rolled out|rolled back|released|upgraded|downgraded|reconfigured|rotated|revoked|migrated|"
                        r"resized|scaled (?:up|down|to)|altered|config(?:uration)? (?:updated|changed|reloaded)|"
                        r"changed from|switched (?:to|from)|new version|applied (?:migration|terraform|manifest))\b", re.I)


ANNOUNCED = re.compile(r"\b(?:retir\w*|deprecat\w*|sunset\w*|shut(?:ting)? (?:down|off)|switch\w* off|turn\w* off|discontinu\w*|end of life|"
                       r"will (?:change|move|stop|remove|expire|require|enforce|rotate|upgrade)|expires?|take effect|cut ?over)\b", re.I)


def announcements(case):
    """Notices of a change that takes effect on a date near the failure."""
    if not case.onset:
        return
    first = (case.healthy_until or case.onset - timedelta(days=2)).date()
    for r in case.store.of("doc", "ticket"):
        begin = int(re.search(r"L(\d+)", r.locator)[1]) if re.search(r"L(\d+)", r.locator) else None
        for number, line in enumerate(r.text.splitlines()):
            days = [parse_time(d) for d in re.findall(r"\b20\d\d-\d\d-\d\d\b", line)]
            days = [d for d in days if d and first <= d.date() <= case.onset.date()]
            if days and begin and ANNOUNCED.search(line):
                text = line.strip(" -*#")
                where = f"L{begin + number}"
                yield Record("change", r.source, where, text, time=max(min(days), case.healthy_until or min(days)),
                             fields={"ref": f"{r.source}:{where}", "message": text, "nature": "announced"})


def unusual_activity(case):
    """Log entries by someone else, of a kind never seen before, shortly before the failure."""
    if not case.onset or not case.healthy_until:
        return
    logs = [r for r in case.store.of("log") if r.time]
    seen = {(r.component, re.sub(r"\d+", "#", r.text[25:90])) for r in logs if r.time <= case.healthy_until}
    known = {r.component for r in logs if r.time <= case.healthy_until}
    about = mechanisms(failure_messages(case))
    for r in logs:
        if case.healthy_until < r.time < case.onset and r.component not in known and not case.finder.abnormal(r) and \
                (r.component, re.sub(r"\d+", "#", r.text[25:90])) not in seen and mechanisms(r.text) & about:
            yield r


def line_shape(r):
    """A log line without its time and numbers, to see how often the same thing is logged."""
    return re.sub(r"\d+", "#", r.text[25:110])


def in_range(address, cidr):
    """Whether an address sits inside a CIDR, without trusting the text to be well formed."""
    try:
        return ipaddress.ip_address(address) in ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return False


ADDRESS_RULES = ("allow", "cidr", "network", "range", "egress", "ingress", "firewall", "acl", "trusted")


def contradicted_settings(case):
    """Settings the failure contradicts by shape, not by sharing a word with it.

    One shape so far: the failure names an address, a setting holds the addresses that are allowed, and
    the address in the failure is not among them. That is a contradiction a reader can check; sharing a
    word is not.
    """
    said = case.symptom_text()
    addresses = sorted(set(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", said)))
    out = []
    for r in case.store.of("config"):
        key, value = str(r.fields.get("key") or ""), str(r.fields.get("value") or "")
        ranges = [v.strip() for v in re.split(r",\s*", value) if "/" in v]
        if not ranges or not any(w in key.lower() for w in ADDRESS_RULES):
            continue
        outside = [a for a in addresses if not any(in_range(a, c) for c in ranges)]
        if not outside:
            continue
        owner = case.owner(r) or r.source
        out.append(Candidate("setting", f"{r.source}:{key}", f"{key} = {value}"[:160], None, r.text,
                             {case.node_of(owner)} - {None}, [(r.source, r.locator, None)], record=r))
        out[-1].contradiction = [f"{outside[0]} is not in {', '.join(ranges)}"]
    return out[:2]


def over_quota(case):
    """A capacity setting the failure contradicts: the storage in use is at or over the limit it allows."""
    said = case.symptom_text().lower()
    if not re.search(r"quota|capacity|out of space|no space", said):
        return []
    used = max((p.value for s in case.store.series
                if re.search(r"used|usage|storage|size|bytes|gb", f"{s.metric} {s.name}", re.I)
                for p in s.points), default=None)
    if used is None:  # a daily series handed over as settings: 2026-12-12.used_gb = 952
        used = max((float(v) for r in case.store.of("config")
                    for k, v in [(str(r.fields.get("key") or ""), str(r.fields.get("value") or ""))]
                    if re.search(r"used|usage|storage|size", k, re.I) and re.fullmatch(r"-?\d+(?:\.\d+)?", v.strip())),
                   default=None)
    out = []
    for r in case.store.of("config"):
        key, value = str(r.fields.get("key") or ""), str(r.fields.get("value") or "")
        if not re.search(r"quota|capacity", key, re.I):
            continue
        numbers = re.findall(r"-?\d+(?:\.\d+)?", value)
        if not numbers:
            continue
        quota = float(numbers[-1])
        if used is None or used < quota:
            continue
        owner = case.owner(r) or r.source
        c = Candidate("setting", f"{r.source}:{key}", f"{key} = {value}"[:160], None, r.text,
                      {case.node_of(owner)} - {None}, [(r.source, r.locator, None)], record=r)
        c.contradiction = [f"{fmt(used)} is at or over the {fmt(quota)} this setting allows"]
        out.append(c)
    return out[:1]


def cron_covers(expression, when):
    """Whether a five-field cron expression has a run on the day of `when`. Day of week only."""
    fields = str(expression).split()
    if len(fields) != 5 or when is None:
        return None
    day = fields[4].replace("7", "0")
    if day in ("*", "?"):
        return True
    wanted = (when.weekday() + 1) % 7  # cron counts Sunday as 0
    for part in day.split(","):
        step = 1
        if "/" in part:
            part, step = part.split("/")
            step = int(step) if step.isdigit() else 1
        if part in ("*", "?"):
            return True
        if "-" in part:
            low, high = part.split("-")[:2]
            if low.strip().isdigit() and high.strip().isdigit() and int(low) <= wanted <= int(high) and (wanted - int(low)) % step == 0:
                return True
        elif part.strip().isdigit() and int(part) == wanted:
            return True
    return False


def outside_schedule(case):
    """A schedule the failure contradicts: the job's own cron has no run on the day it never ran."""
    said = case.symptom_text().lower()
    if not re.search(r"never started|did not run|no run|not run|had not logged|missing|stale|late", said):
        return []
    when = case.signal.time or case.onset
    out = []
    for r in case.store.of("config"):
        key, value = str(r.fields.get("key") or ""), str(r.fields.get("value") or "")
        if not re.search(r"cron|schedule", key, re.I):
            continue
        if cron_covers(value, when) is not False:
            continue
        owner = case.owner(r) or r.source
        c = Candidate("setting", f"{r.source}:{key}", f"{key} = {value}"[:160], None, r.text,
                      {case.node_of(owner)} - {None}, [(r.source, r.locator, None)], record=r)
        c.contradiction = [f"the schedule has no run on {when:%A}"]
        out.append(c)
    return out[:1]


EXPIRED_CERT = re.compile(r"certificate[^.\n]{0,60}(?:has expired|expired|is not yet valid|has not yet valid)|expired certificate", re.I)
EXPIRY_KEY = re.compile(r"expir|not_after|valid_until|valid_to|end_date", re.I)
CERT_KEY = re.compile(r"(?:^|[._\s])(?:cert|certificate|cert_path|crt|pem|keystore)(?:$|[._\s])", re.I)
A_DATE = re.compile(r"(20\d\d)-(\d\d)-(\d\d)")


def expiry_stated(text):
    """Whether the failure itself says a certificate reached its expiry date."""
    return bool(EXPIRED_CERT.search(text or ""))


def expiry_date(value):
    """The date a setting carries, when it carries one."""
    found = A_DATE.search(str(value or ""))
    if not found:
        return None
    try:
        return datetime(int(found[1]), int(found[2]), int(found[3]), tzinfo=timezone.utc)
    except ValueError:
        return None


def expired_certificate(case):
    """A certificate that reached the expiry date its own setting carries.

    The failure says the certificate expired; the setting beside it says when. Two sources, one fact: the
    credential ran out, nobody changed anything, and the change that follows is a renewal, not a restart.
    It is the same shape as the other contradictions: the text and the setting cannot both be right.
    """
    if not expiry_stated(case.symptom_text()):
        return []
    when = case.onset or case.signal.time
    named = {}
    for r in case.store.of("config"):
        if CERT_KEY.search(str(r.fields.get("key") or "")):
            named[r.source] = str(r.fields.get("value") or "")
    out = []
    for r in case.store.of("config"):
        key, value = str(r.fields.get("key") or ""), str(r.fields.get("value") or "")
        date = expiry_date(value)
        if date is None or not EXPIRY_KEY.search(key):
            continue
        if when is not None and date > when:
            continue  # the date is still ahead: this expiry is not the failure
        owner = case.owner(r) or r.source
        where = named.get(r.source) or str(r.fields.get("certificate") or "")
        title = f"the certificate{' at ' + where if where else ''} reached its expiry date, {date:%Y-%m-%d}"
        c = Candidate("expiry", f"{r.source}:{key}", title, date, r.text, {case.node_of(owner)} - {None},
                      [(r.source, r.locator, None)], record=r)
        c.contradiction = [f"the failure says the certificate expired, and {r.source} carries {key}: {date:%Y-%m-%d}"]
        c.certificate = where
        c.expiry = date
        out.append(c)
    return out[:1]


ATTEMPTS = re.compile(r"attempt\s+\d+\s+of\s+(\d+)", re.I)
RETRY_SET = re.compile(r"^\s*\+\s*[\"']?([\w.]*(?:retr|attempt)[\w.]*)[\"']?\s*[:=]\s*[\"']?(\d+)\b", re.I)


def attempts_in(text):
    """How many attempts a message says it made. Four attempts is three retries."""
    found = ATTEMPTS.search(text or "")
    if not found:
        return None
    total = int(found[1])
    return total if 2 <= total <= 20 else None


def attempt_total(case):
    """The attempt count from the failure itself: what the failure says first, then the logs around it."""
    said = attempts_in(case.symptom_text())
    if said:
        return said
    for r in case.store.of("log"):
        said = attempts_in(r.text)
        if said:
            return said
    return None


def retry_count(case, c):
    """The failure's own count against the retry number a change set.

    A log that says "attempt 1 of 4" is a job that made four attempts, so three retries. A change in the
    window that sets the retry count to exactly that is evidence of the same mechanism, not a shared word.
    """
    total = getattr(case, "attempts", None) or attempt_total(case)
    if not total:
        return None
    for line in c.text.splitlines():  # a diff inside a YAML file keeps its indentation
        found = RETRY_SET.match(line)
        if found and int(found[2]) + 1 == total:
            return Test("the failure's own count", "supports", W["retry_count"],
                        f"The log shows attempt 1 of {total}, which is {total - 1} retries, and this change set "
                        f"{found[1]} = {found[2]}.", c.cites[:1])
    return None


def gather_candidates(case):
    out = []
    for r in case.store.of("change"):
        title = (r.fields.get("message") or r.text).strip().split("\n")[0][:140]
        out.append(Candidate("change", r.fields.get("ref", r.locator), title, r.time, r.text, nodes_of_change(case, r),
                             [(r.source, r.locator, None)], record=r, files=r.fields.get("files", [])))
    seen = Counter(line_shape(r) for r in case.store.of("log"))
    for r in case.store.of("log"):
        if LOG_CHANGE.search(r.text) and not case.finder.abnormal(r) and seen[line_shape(r)] <= 2:
            out.append(Candidate("change", f"{r.source}:{r.locator}", r.text.split("\n")[0][:140], r.time, r.text,
                                 case.nodes_in(r.text) | ({r.component} if r.component else set()),
                                 [(r.source, r.locator, None)], record=r))
    for r in announcements(case):
        out.append(Candidate("change", r.fields["ref"], r.text[:200], r.time, r.text, case.nodes_in(r.text), [(r.source, r.locator, None)], record=r))
    for r in unusual_activity(case):
        text = clean_message(r)
        entry = Record("change", r.source, r.locator, r.text, time=r.time, fields={"ref": r.component or r.locator, "message": f"{r.component}: {text}", "nature": "activity"})
        out.append(Candidate("change", entry.fields["ref"], f"{r.component}: {text}"[:200], r.time, r.text, case.nodes_in(r.text) | {r.component} - {None},
                             [(r.source, r.locator, None)], record=entry))
    for a in case.anomalies:
        if a.kind == "shape" and case.relevant(a):
            # The change took effect with the first differing file, whose day began at healthy_until.
            out.append(Candidate("source_change", a.cites[0][0], a.summary, a.healthy_until, a.text + " " + a.summary,
                                 {case.node_of(a.entity)}, a.cites, anomaly=a))
    picked = set()
    feeds = {}
    for a in case.anomalies:
        if a.kind == "metric" and a.cites[0][1].startswith("stats:") and case.relevant(a):
            feeds.setdefault(case.node_of(a.entity), []).append(a)
    for node, group in feeds.items():
        if any(c.kind == "source_change" and node in c.nodes for c in out):
            continue
        # Row counts say the most, then a value never seen before, then everything else.
        group.sort(key=lambda a: (not a.cites[0][1].startswith("stats:rows"), not (re.search(" share (?:where|written like) ", a.summary) and not a.before), a.summary))
        parts = [f"{a.cites[0][1][6:]} went from a usual {fmt(a.before)} to {fmt(a.after)}" for a in group[:3]]
        picked.add(node)
        out.append(Candidate("source_change", group[0].cites[0][0], f"in {group[0].cites[0][0]}, {' and '.join(parts)}",
                             min(a.healthy_until for a in group), " ".join(a.summary for a in group), {node},
                             [c for a in group[:3] for c in a.cites], anomaly=group[0]))
    for c in contradicted_settings(case) + over_quota(case) + outside_schedule(case) + expired_certificate(case):
        if c.ref not in {o.ref for o in out}:
            out.append(c)
    rank = {"error": 0, "warning": 1, "late": 2, "metric": 3}
    firsts = [a for a in case.anomalies if a.kind in rank and case.at_origin(a)]
    for a in sorted(firsts, key=lambda a: (rank[a.kind], a.time)):
        node = case.place(a)
        if node not in picked and len(picked) < 3:
            picked.add(node)
            same = [b for b in firsts if case.place(b) == node and b.kind != "metric"] or [a]
            out.append(Candidate("condition", f"{a.entity or a.cites[0][0]} at {a.time:%Y-%m-%dT%H:%M:%SZ}", same[0].summary,
                                 same[0].time, " ".join(b.text for b in same), {node} if node else set(), same[0].cites, anomaly=same[0]))
    return out


# ---------------------------------------------------------------- tests


LIBRARY = re.compile(r"^[+-]\s*[\"']?([A-Za-z][\w.@/-]*?)[\"']?\s*(?:\[[\w,]+\])?\s*(?:[=~^<>!]=|[:=@])\s*[\"']?[\^~v]?(\d[\w.-]*)")
PINS = re.compile(r"(^|/)(requirements[\w-]*\.(?:txt|in)|constraints\.txt|pyproject\.toml|poetry\.lock|setup\.(?:py|cfg)|package(?:-lock)?\.json|"
                  r"yarn\.lock|pom\.xml|build\.gradle(?:\.kts)?|build\.sbt|go\.mod|cargo\.toml|gemfile(?:\.lock)?|environment\.ya?ml|dockerfile)$", re.I)


def library_moves(c):
    """Libraries whose pinned version this change moves: name -> (old, new)."""
    if not any(PINS.search(f) for f in c.files):
        return {}
    old, new = {}, {}
    for line in changed_lines(c.text):
        found = LIBRARY.match(line)
        if found:
            (new if line[0] == "+" else old)[found[1].lower()] = found[2]
    return {name: (old.get(name), new.get(name)) for name in {**old, **new} if old.get(name) != new.get(name)}


def what_changed(record):
    """What an edit did, read from the edit itself; the author's own description comes second."""
    lines = changed_lines(record.text)
    said = (record.fields.get("message") or record.text).strip().split("\n")[0][:140]
    minus = [l[1:].strip() for l in lines if l[0] == "-" and l[1:].strip()]
    plus = [l[1:].strip() for l in lines if l[0] == "+" and l[1:].strip()]
    if not minus and not plus:
        return said
    files = record.fields.get("files") or [str(pick(record.fields, ("object", "service", "component", "target", "resource", "system")) or "a file")]
    cut = lambda t: t if len(t) <= 110 else t[:107] + "..."
    if len(minus) == 1 and len(plus) == 1:
        did = f"`{cut(minus[0])}` became `{cut(plus[0])}`"
    elif minus and not plus:
        did = f"`{cut(minus[0])}` was removed" + (f" with {len(minus) - 1} more line(s)" if len(minus) > 1 else "")
    elif plus and not minus:
        did = f"`{cut(plus[0])}` was added" + (f" with {len(plus) - 1} more line(s)" if len(plus) > 1 else "")
    else:
        did = f"{len(minus)} line(s) were replaced by {len(plus)}, including `{cut(plus[0])}`"
    ref = str(record.fields.get("ref", ""))
    return f"In {files[0]}, {did} ({ref[:12]}, described as '{said}')"


def mechanisms(text):
    return {name for name, pattern in MECHANISMS.items() if pattern.search(text)}


PRODUCTS = re.compile(r"(?:big ?query|data(?:flow|proc|bricks|frame)|pub ?sub|git(?:hub|lab)|postgre\w*|mysql|java ?script|type ?script|open ?ssl|cloud\w*)$", re.I)


def named_things(case):
    """Identifiers in the failure message that no healthy log line ever used: the thing that is missing, unknown or refused."""
    said = failure_messages(case)
    usual = " ".join(r.text for r in case.store.of("log") if not case.finder.abnormal(r)).lower()
    quoted = re.findall(r"['\"`]([A-Za-z_][\w.-]{2,60})['\"`]", said)
    quoted += re.findall(r"\b(?:[A-Z][a-z0-9]+){2,}\b", said)
    shaped = re.findall(r"\b(?:[a-z]+[A-Z]\w*|[A-Za-z]+_\w+|[A-Z][A-Z0-9]+_[A-Z0-9_]+)\b", said)
    places = {n.lower() for n in case.graph.nodes | case.components}
    kinds = re.compile(r"\w*(?:error|exception|timeout|failure)$", re.I)
    return {w for w in quoted + shaped if w.lower() not in usual and w.lower() not in places and w.lower() not in COMMON
            and not kinds.match(w) and not PRODUCTS.match(w)}


def edits_named_thing(case, c):
    """The most specific link there is: the failure names something, and this change edits exactly that."""
    lines = " ".join(l[1:] for l in changed_lines(c.text)) or changed_words(c) + " " + c.title
    for thing in sorted(case.named, key=len, reverse=True):
        if re.search(r"(?<![\w-])" + re.escape(thing) + r"(?![\w-])", lines):
            return thing
    return None


def failure_messages(case):
    """What the first failing place said, without stack traces, whose code would add misleading words."""
    said = [a.summary for a in case.anomalies if a.kind in ("error", "warning") and case.at_origin(a)]
    plain = [s for s in said if "Traceback" not in s and "traceback" not in s]
    return " ".join(plain or [s.split("Traceback")[0] + " " + s[-160:] for s in said])


def changed_words(c):
    """The part of a change that is new or gone. In 'key = value' lines the key matters too."""
    fields = getattr(c.record, "fields", None) or {}
    lines = changed_lines(c.text)
    if not lines:
        skip = (*TIME_KEYS, "actor", "user", "principalemail", "ref", "files", "message", "nature")
        # The description counts only when there is nothing better, because it is a claim about the change.
        return " ".join(f"{k}={v}" for k, v in fields.items() if k.split(".")[-1].lower() not in skip) or c.text
    setting = re.compile(r"^[+-]\s*[\"']?[\w.-]+[\"']?\s*[:=]\s*[^()]*$")
    out = [l[1:] for l in lines if setting.match(l)]
    rest = [set(re.findall(r"[\w.]+", l[1:])) | {l[0]} for l in lines if not setting.match(l)]
    plus = set().union(*[w for w in rest if "+" in w] or [set()])
    minus = set().union(*[w for w in rest if "-" in w] or [set()])
    return " ".join(out + sorted((plus ^ minus) - {"+", "-"}))


def judge(case, candidates):
    """Run every test on every candidate, then turn the scores into probabilities."""
    symptom = case.symptom_text()
    symptom_tokens, messages = tokens(symptom), failure_messages(case)
    moved = [a for a in case.anomalies if a.kind == "metric" and case.at_origin(a)]
    numbers = " ".join(a.summary + (" fewer rows" if a.after < a.before else " more rows") * bool(re.search(r"\brow|count|volume", a.summary))
                       for a in moved) if not messages else ""
    case.named = named_things(case)
    case.attempts = attempt_total(case)
    outside = OUTSIDE.search(messages)
    before = case.survived(outside[0]) if outside else None
    blocking = None if before else outside  # trouble that used to be survived does not rule a change out
    for c in candidates:
        if c.kind != "condition":
            # A data change is itself a symptom, so compare it with everything else that went wrong.
            seen = symptom_tokens if c.kind == "change" else tokens(" ".join(
                [case.signal.text] + [a.text + " " + a.summary for a in case.anomalies
                                      if a.kind != "alert" and not c.nodes & {case.node_of(a.entity)}]))
            trace = named_in_trace(c, symptom, blocking)
            again = woken(case, c, numbers) if c.kind == "change" else None
            here = (Test("location", "supports", W["named_in_message"],
                         f"The setting and the failure are about the same thing: {c.contradiction[0]}.", c.cites[:1])
                    if c.kind == "setting" and getattr(c, "contradiction", None) else location(case, c, messages))
            when, mech = timing(case, c, trace.points >= 1.5, again), mechanism(case, c, seen)
            if c.kind == "expiry":
                # An expiry carries its own date, so there is no change to time and no outside reason to weigh.
                when = Test("timing", "unknown", 0, "An expiry has no change time: the date is in the setting itself.", c.cites[:1])
                here = Test("location", "supports", W["named_in_message"],
                            f"The failure and the setting are about the same thing: {c.contradiction[0]}.", c.cites[:1])
                mech = Test("same mechanism", "supports", W["same_mechanism"],
                            "The failure says the certificate expired, and the setting beside it carries that date.")
            counted = retry_count(case, c) if c.kind == "change" else None
            if counted:
                # The count in the failure is the number this change set: that is a tie by content, so an
                # earlier healthy run does not rule the change out. A retry setting only shows itself on a
                # run that fails or is slow, and this failure is one.
                if when.outcome == "refutes":
                    when = Test("timing", "unknown", W["healthy_but_dormant"],
                                "The platform ran once more before this failure, but a retry setting only shows itself on "
                                "a run that fails or is slow, and this failure is one.", counted.cites)
                if mech.outcome != "supports":
                    mech = Test("same mechanism", "supports", W["same_mechanism"],
                                f"What the change set is the number the failure reports: {counted.finding}", counted.cites)
            c.tests += [when, here, mech]
            if c.kind == "change":
                thing = edits_named_thing(case, c)
                if thing:
                    c.tests.append(Test("named in the failure", "supports", round(W["edits_named_thing"] * telling(c), 2),
                                        f"The failure names {thing}, and this change is about {thing}."))
                if counted:
                    c.tests.append(counted)
                c.tests += [trace, effect(case, c, candidates), fit(c, messages, numbers, trace.points > 0 or bool(thing), blocking, before)]
    explained = [c for c in candidates if c.kind == "change" and c.score >= 3 and proven(c)]
    for c in candidates:
        if c.kind == "condition":
            if c.anomaly.kind == "late" and not any(case.graph.upstream(n) for n in c.nodes):
                c.tests.append(Test("first in line", "supports", W["first_in_line"], "This step was late and nothing on the platform comes before it, "
                                                                                     "so the delay was already there on arrival.", c.cites[:1]))
            elif before:
                c.tests.append(Test("outside condition", "unknown", 0, f"The message says '{outside[0]}', but the same was logged on {before.time:%Y-%m-%d} and the "
                                                                       "work still finished that day. On its own it does not explain this.", [(before.source, before.locator, None)]))
            else:
                c.tests.append(Test("outside condition", "supports" if outside else "unknown", W["outside_condition"] if outside else 0,
                                    f"The message '{outside[0]}' describes a condition outside this pipeline's own code." if outside
                                    else "The message does not point to an outside condition.", c.cites[:1]))
        if c.kind in ("setting", "expiry"):
            c.tests.append(Test("shared details", "supports", W["shared_identifiers_max"],
                                f"The failure contradicts this setting: {c.contradiction[0]}."
                                if getattr(c, "contradiction", None) else "This setting contradicts the failure.", c.cites[:1]))
        if c.kind in ("condition", "source_change"):
            by = [e for e in explained if e.nodes and any(case.related(n, c.nodes) is not None for n in e.nodes)] or (
                explained if c.kind == "condition" else [])
            if by:
                c.tests.append(Test("already explained", "refutes", W["change_explains"],
                                    f"An earlier change explains this: {by[0].title}", by[0].cites[:1]))
            elif c.kind == "condition" and not any(o.kind == "source_change" and o.score >= 3 for o in candidates):
                c.tests.append(Test("no earlier change", "supports", W["no_change_explains"],
                                    "No recorded change accounts for this failure."))
            contradicted = [s for s in candidates if s.kind == "setting" and getattr(s, "contradiction", None) and tokens(s.text) & tokens(c.text)]
            if contradicted and not by:
                c.tests.append(Test("already explained", "refutes", W["change_explains"],
                                    f"A setting in the folder explains this: {contradicted[0].title}",
                                    contradicted[0].cites[:1]))
    settle(candidates)
    return sorted(candidates, key=lambda c: (-c.score, c.ref))


def settle(candidates):
    """Each cause's share of the total weight. Where a model gave opinions, the lower share with or without them counts."""
    def shares(points):
        weights = [math.exp(p) for p in points]
        return [w / (math.exp(W["unknown_cause"]) + sum(weights)) for w in weights]

    unaided = [sum(t.points for t in c.tests if t.name != "model opinion") for c in candidates]
    for c, one, other in zip(candidates, shares([c.score for c in candidates]), shares(unaided)):
        c.probability = min(one, other)


def proven(c):
    """More than being nearby: something ties the content of this change to the failure."""
    return any(t.points >= 0.5 for t in c.tests
               if t.name in ("shared details", "stack trace", "same mechanism", "named in the failure",
                             "the failure's own count"))


def woken(case, c, numbers):
    """A step ran again for the first time since a change that touched how repeats are handled."""
    again = next((a for a in case.anomalies if a.kind == "repeat" and case.at_origin_or_feeds(a)), None)
    both = "duplicates" in mechanisms(changed_words(c)) and "duplicates" in mechanisms(numbers)
    return again if again and both and c.time and c.time < again.time else None


def fit(c, messages, numbers, in_trace, outside=None, survived=None):
    """If the failure names an outside reason, a change is only to blame if it bears on that reason."""
    changed = changed_words(c)
    common = mechanisms(messages or numbers) & mechanisms(changed)
    if not survived:  # trying again matters only for trouble that trying again used to get past
        common.discard("repeated attempts")
    if common:
        return Test("same mechanism", "supports", round(W["same_mechanism"] * telling(c), 2), f"What changed and what failed are both about {', '.join(sorted(common))}.")
    linked = in_trace or any(t.name in ("shared details", "the failure's own count") and t.points >= 0.5 for t in c.tests)
    if outside and not linked:
        return Test("same mechanism", "refutes", W["does_not_fit"], f"The failure message says '{outside[0]}'. Nothing in this change bears on that.")
    return Test("same mechanism", "unknown", 0, "The change and the failure do not clearly concern the same mechanism.")


def timing(case, c, in_trace=False, again=None):
    onset, healthy = case.onset, case.healthy_until
    if c.time is None or onset is None:
        return Test("timing", "unknown", 0, "The time of this change is not recorded." if c.time is None else "The start is unknown.")
    if c.time > onset:
        return Test("timing", "refutes", W["after_onset"], f"It happened after the failure began at {onset:%Y-%m-%d %H:%M:%S}Z.")
    if healthy is None:
        near = onset - c.time <= timedelta(days=2)
        return Test("timing", "supports" if near else "unknown", W["recent_no_baseline"] if near else 0,
                    f"It came {span(onset - c.time)} before the failure. There is no earlier healthy run to compare with.")
    if c.time >= healthy:
        return Test("timing", "supports", W["in_window"], f"It falls between the last healthy run ({healthy:%Y-%m-%d %H:%M}Z) and "
                                                          f"the first failure ({onset:%Y-%m-%d %H:%M}Z).")
    if again:
        return Test("timing", "unknown", W["healthy_but_dormant"], f"The system still worked after this change, until {again.summary}.", again.cites)
    if in_trace:
        return Test("timing", "unknown", W["healthy_but_dormant"], f"The system still worked {span(healthy - c.time)} after this change, "
                                                                   "but a fault like this can wait for the input that triggers it.")
    return Test("timing", "refutes", W["healthy_since"], f"The system still worked at {healthy:%Y-%m-%d %H:%M}Z, "
                                                         f"{span(healthy - c.time)} after this change.")


def span(delta):
    hours = delta.total_seconds() / 3600
    return f"{hours / 24:.0f} days" if hours >= 48 else f"{hours:.0f} hours" if hours >= 2 else f"{hours * 60:.0f} minutes"


def shared_setting(case, c):
    """A specific value, such as a network or an account, that this change edits and the failing step is configured with."""
    lines = " ".join(l[1:] for l in changed_lines(c.text)) or changed_words(c)
    for r in case.store.of("config"):
        value = str(r.fields["value"]).strip("\"'")
        if len(value) >= 5 and re.search(r"[A-Za-z]", value) and value.lower() not in COMMON and re.search(r"[-_./@:]", value) and \
                case.owner(r) in case.origins and re.search(r"(?<![\w-])" + re.escape(value) + r"(?![\w-])", lines):
            return value, r
    return None


def named_resource(case, c, messages):
    """Something this change was applied to that the failure message mentions by name."""
    fields = getattr(c.record, "fields", None) or {}
    targets = {str(v) for k, v in fields.items() if k.split(".")[-1].lower() in ("resource", "resource_name", "resourcename", "target", "object", "secret", "account", "member")}
    for target in sorted(targets):
        for name in {target, target.rpartition("/")[2], target.partition(":")[2].partition("@")[0]}:
            if len(name) >= 4 and name.lower() not in COMMON and re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", messages, re.I):
                return name
    return None


def location(case, c, messages=""):
    if not c.nodes or not case.origins:
        return Test("location", "unknown", 0, "The evidence does not say which component this change belongs to.")
    names = ", ".join(sorted(c.nodes)[:3])
    near = [d for d in (case.related(n, case.origins) for n in c.nodes) if d is not None]
    clear = case.normal_between(min(c.nodes, key=lambda n: (case.related(n, case.origins) is None, case.related(n, case.origins) or 0, n)), c.time) if near and min(near) else None
    if clear:
        step, m = clear
        return Test("location", "supports", W["touches_past_normal"], f"It touches {names}, which feeds the place the trouble starts. But {step} lies "
                    f"on the way and was still normal afterwards ({m['series'].name} was {fmt(m['current'].value)}, usually {fmt(m['usual'])}).",
                    [(m["current"].source, m["current"].locator, None)])
    if near:
        return Test("location", "supports", W["touches_origin"], f"It touches {names}, which feeds or is the place the trouble "
                                                                 f"starts ({', '.join(sorted(case.origins)[:3])}).")
    if c.kind == "change" and edits_named_thing(case, c):
        return Test("location", "unknown", 0, f"It touches {names}. No recorded dependency leads from there to the failure, but the failure names what it edits.")
    named = named_resource(case, c, messages)
    if named:
        return Test("location", "supports", W["named_in_message"], f"The failure message itself names {named}, which this change was applied to.")
    common = {p for n in c.nodes for p in case.graph.parents.get(n, ())} & (case.origins | {p for o in case.origins for p in case.graph.parents.get(o, ())})
    if common:
        return Test("location", "supports", W["shares_resource"], f"It uses {', '.join(sorted(common)[:2])}, which the failing step also needs.")
    setting = shared_setting(case, c)
    if setting:
        return Test("location", "supports", W["shared_setting"], f"It edits {setting[0]}, which {case.owner(setting[1])} is set up to use.",
                    [(setting[1].source, setting[1].locator, None)])
    if any(case.related(n, case.signal_nodes) is not None for n in c.nodes):
        return Test("location", "unknown", W["touches_path_only"], f"It touches {names}, which is on the path to the alert but "
                                                                   "after the place the trouble starts.")
    if case.graph.nodes & (c.nodes | case.origins):
        return Test("location", "refutes", W["touches_unrelated"], f"It touches {names}, which nothing in the failing path depends on.")
    return Test("location", "refutes", W["unrelated_no_graph"], f"It touches {names}, not {', '.join(sorted(case.origins)[:3])}.")


def mechanism(case, c, symptom_tokens):
    if c.kind == "change" and changed_lines(c.text):
        moved, every = moved_tokens(c.text)
        moved |= tokens(changed_words(c))
    else:
        moved = every = tokens(changed_words(c) if c.kind == "change" else c.text)
    # The component's own name is already counted under location.
    places = {n.lower() for n in case.graph.nodes | case.components}
    shared = sorted(((case.weight(t) * (1.5 if t in moved else 0.25), t) for t in (every & symptom_tokens) - places), reverse=True)
    shared = [(w, t) for w, t in shared if w > 0.2][:5]
    c.shared = [t for _, t in shared]
    points = min(sum(w for w, _ in shared), W["shared_identifiers_max"]) * telling(c)
    if not shared:
        return Test("shared details", "unknown", 0, "Nothing specific in this change appears in the failure's own messages or numbers.")
    return Test("shared details", "supports", round(points, 2), "The change and the failure both mention "
                + ", ".join(t.lstrip("#") for t in c.shared) + ".")


def telling(c):
    """How much a match says. A change that wrote hundreds of lines matches nearly any failure."""
    return min(1.0, LIMITS["telling_lines"] / max(len(changed_lines(c.text)), 1)) if c.kind == "change" else 1.0


def named_in_trace(c, symptom, outside=None):
    """Does a stack trace stop on a line this change wrote? The same file alone proves nothing."""
    moved = library_moves(c)
    inside = {n.lower().replace("_", "-") for n in re.findall(r"(?:site-packages|dist-packages|node_modules)[/\\]+@?([\w.-]+)", symptom)}
    inside |= {n.lower() for n in re.findall(r"\bat ((?:[\w$]+\.)+)", symptom)}
    for library, (old, new) in sorted(moved.items()):
        short_name = library.rpartition("/")[2].rpartition(":")[2].replace("_", "-")
        if short_name in inside or any(short_name in re.split(r"[.]", n) for n in inside):
            return Test("stack trace", "supports", W["library_in_trace"], f"The stack trace ends inside {short_name}, which this change moved "
                                                                          f"from {old or 'no fixed version'} to {new or 'no fixed version'}.")
    if "raceback" not in symptom and not re.search(r"\bat [\w.$]+\([\w.]+:\d+\)", symptom):
        return Test("stack trace", "unknown", 0, "There is no stack trace to compare with.")
    if outside:
        return Test("stack trace", "unknown", 0, f"The failure message says '{outside[0]}', so the stack trace only shows which line was waiting on something else.")
    flat = re.sub(r"\s+", " ", symptom)
    for line in changed_lines(c.text):
        body = re.sub(r"\s+", " ", line[1:]).strip()
        if line[0] == "+" and len(body) >= 12 and body in flat:
            return Test("stack trace", "supports", round(W["trace_hits_changed_line"] * telling(c), 2), f"The stack trace stops on a line this change wrote: `{body[:100]}`.")
    frames = {(m[0].replace("\\", "/").rpartition("/")[2], int(m[1])) for m in re.findall(r'File "([^"]+)", line (\d+)', symptom)}
    frames |= {(f, int(n)) for f, n in re.findall(r"\(([\w.]+):(\d+)\)", symptom)}
    current, same_file = None, None
    for line in c.text.splitlines():
        if line.startswith("+++ "):
            current = line[4:].rpartition("/")[2].strip()
        hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
        if hunk and current:
            first, count = int(hunk[1]), int(hunk[2] or 1)
            for name, number in frames:
                if name == current:
                    same_file = name
                    if first <= number < first + max(count, 1):
                        return Test("stack trace", "supports", round(W["trace_hits_changed_line"] * telling(c), 2),
                                    f"The stack trace passes through {name} line {number}, which this change wrote.")
    return Test("stack trace", "unknown", 0, f"The stack trace passes through {same_file}, but not through the lines this change touched."
                if same_file else "The stack trace does not pass through this change.")


def effect(case, c, candidates=()):
    same = lambda o: re.sub(r"\d+", "#", o.title)
    if not changed_lines(c.text) and sum(1 for o in candidates if o.kind == "change" and same(o) == same(c)) >= 4:
        return Test("real effect", "refutes", W["routine"], "The same action is taken regularly, so it is routine.")
    if c.record is not None and c.record.fields.get("initial"):
        return Test("real effect", "refutes", W["initial_import"], "This is the first import of the code, not a later change.")
    lines = changed_lines(c.text)
    if not lines:
        return Test("real effect", "unknown", 0, "No line-by-line difference is available.")
    inert = lambda l: not l[1:].strip() or l[1:].strip().startswith(("#", "//", "--", "/*", "*"))
    docs = c.files and all(re.search(r"\.(md|rst|txt)$|(^|/)(docs?|tests?)/", f) and not PINS.search(f) for f in c.files)
    if docs or all(inert(l) for l in lines):
        return Test("real effect", "refutes", W["no_effect_edit"], "It only edits documentation, comments or tests.")
    return Test("real effect", "supports", 0, f"It changes {len(lines)} line(s) that run or are read at run time.")


# ---------------------------------------------------------------- real incident or false alarm


def planned_events(case):
    """Entries such as maintenance windows or holidays that cover the time of the signal."""
    s, out = case.signal, []
    if not s.time:
        return out
    days = {s.time.date().isoformat(), *re.findall(r"\b20\d\d-\d\d-\d\d\b", s.text)}
    sections = {}
    for r in case.store.of("config"):
        sections.setdefault((r.source, section_of(r.fields["key"])[0]), []).append(r)
    for (source, parent), records in sections.items():
        text = "; ".join(r.text.split(".")[-1] if "." in r.text.split(" = ")[0] else r.text for r in records)
        if not PLANNED.search(f"{source} {parent} {text}"):
            continue
        times = [parse_time(r.fields["value"]) for r in records]
        dated = [r for r, t in zip(records, times) if t]
        exact = [r for r in dated if str(r.fields["value"])[:10] in days and len(str(r.fields["value"])) <= 10]
        clock = sorted(t for r, t in zip(records, times) if t and len(str(r.fields["value"])) > 10)
        if exact or len(clock) >= 2 and clock[0] <= s.time <= clock[-1] + timedelta(minutes=30):
            named = {str(r.fields["value"]) for r in records if section_of(r.fields["key"])[1].lower() in (
                "target", "service", "system", "resource", "component", "entity", "table", "scope", "applies_to", "job")}
            out.append((text, named, [(r.source, r.locator, None) for r in (exact or dated)[:1] + [x for x in records if x not in dated][:2]]))
    for r in case.store.of("doc", "log", "change"):
        for line in r.text.splitlines():
            if PLANNED.search(line) and any(d in line for d in days) and r.kind == "doc":
                out.append((line.strip(), case.nodes_in(line), [(r.source, r.locator, line.strip()[:60])]))
    return out


def recovered(case, errors):
    """Later success lines from every component that failed, if there are any."""
    proof = []
    for entity in dict.fromkeys(a.entity for a in errors):
        last = max(a.last or a.time for a in errors if a.entity == entity)
        good = [r for r in case.store.of("log") if r.time and r.time > last and r.component == entity
                and not case.finder.abnormal(r) and re.search(r"succe\w+|complet\w+|recovered|finished|published|processed|loaded", r.text, re.I)]
        if not good:
            return []
        proof.append((good[0].source, good[0].locator, None))
    return proof


def decide(case, candidates):
    """Weigh whether the signal is a real incident. Returns decision, confidence, reasons and a kind."""
    s, reasons = case.signal, []
    add = lambda points, text, cites=(): reasons.append((points, text, list(cites)))
    near = [a for a in case.anomalies if case.relevant(a)]
    errors = [a for a in near if a.kind in ("error", "warning")]
    numbers = [a for a in near if a.kind == "metric"]
    shapes = [a for a in near if a.kind == "shape"]
    late = [a for a in near if a.kind == "late" and case.at_origin(a)]
    m = case.measured()
    healed = recovered(case, errors) if errors else []
    later = case.back_to_normal(m) if m and healed and m["odd"] and not m["seasonal"] else None
    if m and healed and m["odd"] and not m["seasonal"] and not later:
        healed = []
    fed = None if m and m["odd"] and not m["seasonal"] else case.fed_as_usual()
    if fed and errors:
        writer, record = fed
        watcher = ", ".join(sorted({str(a.entity) for a in errors}))
        add(-4.0, f"{writer}, which writes {s.entity}, finished on schedule at {record.time:%Y-%m-%d %H:%M}Z.", [(record.source, record.locator, None)])
        add(0.5, f"The only failure is in {watcher}, which does not feed {s.entity}: {errors[0].summary}", errors[0].cites)
    elif errors:
        add(2.5, f"{len(errors)} new kind(s) of failure message appeared, starting with: {errors[0].summary}", errors[0].cites)
    if late and not errors:
        add(1.5, f"Work that normally comes at a fixed time was late: {late[0].summary}", late[0].cites)
    if shapes:
        add(1.5, f"The incoming data changed: {shapes[0].summary}", shapes[0].cites)
    normal = m and (not m["odd"] or m["seasonal"])
    if m:
        here = [(m["current"].source, m["current"].locator, None)]
        if normal:
            why = (f"about the same as {m['season']} before ({fmt(m['seasonal'].value)})" if m["seasonal"] and m["odd"]
                   else f"in line with its usual {fmt(m['usual'])}")
            before = m["seasonal"] or m["last_good"]
            add(-3.0, f"The number behind the alert is {fmt(m['current'].value)}, {why}.", here + [(before.source, before.locator, None)])
        else:
            add(1.5, f"The number behind the alert is {fmt(m['current'].value)}; the usual value is {fmt(m['usual'])}.",
                here + [(m["last_good"].source, m["last_good"].locator, None)])
    elif numbers:
        incoming = numbers[0].cites[0][1].startswith("stats:")
        add(1.5 if incoming else 1.0, f"{'The incoming data' if incoming else 'Related numbers'} moved: {numbers[0].summary}", numbers[0].cites)
    rule = next((c for c in candidates if c.kind == "change" and rule_change(case, c)), None)
    proof = old_limit(case, rule) if rule and normal else None
    if rule and normal:
        add(-1.5, f"The alert rule itself was changed: {rule.title}" + (
            f". Under the old limit of {fmt(proof)} this value would not have raised an alert." if proof is not None else ""), rule.cites)
    kind, plan = "incident", None
    for text, named, cites in planned_events(case):
        targets = {case.node_of(n) for n in named}
        scope = case.signal_nodes | case.origins | {s.entity}
        fits = bool(targets & scope) or any(case.related(t, scope - {None}) is not None for t in targets)
        fits = fits or any(n.lower() in (s.text + case.symptom_text()).lower() for n in named)
        if named and not fits:
            continue
        percent = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
        if m and percent and m["usual"]:
            actual, expected = 100 * m["current"].value / m["usual"], float(percent[1])
            if abs(actual - expected) > 12:
                add(0, f"A planned event covers this time ({text}), but the value is {actual:.0f}% of normal, not {expected:.0f}%.", cites)
                continue
        elif errors and not named:
            add(0, f"A planned event covers this time ({text}), but it does not explain the failure messages.", cites)
            continue
        plan = (text, cites)
        add(-5.0 if errors else -4.0, f"This was expected. A planned event covers this time: {text}", cites)
        break
    if healed:
        add(-3.5, "The failing step succeeded again on its own in the same period.", healed)
        if later:
            add(-2.0, f"The number behind the alert was back to {fmt(later.value)} by {later.time:%Y-%m-%d %H:%M}Z.", [(later.source, later.locator, None)])
    total = sum(p for p, _, _ in reasons)
    decision = "real_incident" if total >= 1.5 else "false_alarm" if total <= -1 else "inconclusive"
    if decision == "false_alarm":
        kind = "planned" if plan else "rule" if rule and normal else "transient" if healed else "monitor" if fed else "normal_value"
    if decision == "inconclusive" and not reasons:
        add(0, "Nothing besides the signal itself was found, so it can be neither confirmed nor ruled out.", signal_cite(case))
    confidence = 1 / (1 + math.exp(-abs(total))) if decision != "inconclusive" else 0.5
    return {"decision": decision, "kind": kind, "confidence": round(min(confidence, LIMITS["confidence_cap"]), 2),
            "reasons": reasons, "plan": plan, "rule": rule, "healed": healed, "measured": m, "proof": proof}


def signal_cite(case):
    r = case.signal.record
    return [(r.source, r.locator, None)] if r is not None else []


def old_limit(case, c):
    """The previous limit, if today's value would have passed it."""
    s = case.signal
    if s.observed is None or s.threshold is None:
        return None
    for line in changed_lines(c.text):
        for text in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])", line[1:]) if line[0] == "-" else []:
            old = float(text)
            if old != s.threshold and (s.observed >= old if s.observed < s.threshold else s.observed <= old):
                return old
    return None


def rule_change(case, c):
    """Does this change edit the rule that fired?"""
    s = case.signal
    if s.threshold is None or not c.record:
        return False
    new = [l for l in changed_lines(c.text) if l[0] == "+"]
    old = [l for l in changed_lines(c.text) if l[0] == "-"]
    holds = lambda ls: any(re.search(r"(?<![\d.])" + re.escape(f"{s.threshold:g}") + r"(?![\d.])", l.replace("_", "")) for l in ls)
    return holds(new) and not holds(old) and bool(c.nodes & (case.signal_nodes | {s.rule, s.entity}))


# ---------------------------------------------------------------- domain, severity, gaps


def failure_domain(case, root, verdict):
    scores = Counter()
    text = (root.text if root else "") + " " + (" ".join(root.files) if root else "")
    symptom = case.symptom_text()
    for domain, patterns in DOMAINS.items():
        scores[domain] = 1.2 * min(sum(bool(p.search(text)) for p in patterns), 4) + min(sum(bool(p.search(symptom)) for p in patterns), 4)
    files = root.files if root else []
    if any(f.endswith((".sql", ".sqlx")) for f in files):
        scores["sql_transformation"] += 3
    if any(re.search(r"\.(py|java|scala|js|ts|go|rb|kt)$", f) for f in files):
        scores["application_code"] += 2.5
    if any(re.search(r"\.(toml|ya?ml|ini|cfg|conf|env|tf|tfvars|json|properties|config)$", f) for f in files):
        scores["configuration_change"] += 1.5
    if root and root.kind == "change" and not files and (before_after(root.record.fields) or any(
            re.match(r"[+-]\s*[\w.\"-]+\s*[:=]", l) for l in changed_lines(root.text))):
        scores["configuration_change"] += 2.5
    if re.search(r"(?:unknown|no such|unrecognized|unexpected|missing) (?:required )?(?:field|column|property|name)\b", failure_messages(case), re.I) and not any(
            f.endswith((".sql", ".sqlx")) for f in files):
        scores["schema_contract"] += 2
    if root and root.kind == "source_change":
        scores["schema_contract" if root.anomaly.kind == "shape" else "data_quality"] += 4
    if root and root.kind == "expiry":
        scores["auth_connectivity"] += 3
    if verdict["kind"] == "rule":
        scores["configuration_change"] += 6
    if verdict["kind"] in ("planned", "normal_value") and not any(a.kind == "error" for a in case.anomalies):
        scores["data_quality"] += 4
    if root and root.kind == "condition" and root.anomaly.kind == "late":
        scores["pipeline"] += 3
    if root and root.kind == "condition" and root.anomaly.kind == "metric":
        scores["data_quality"] += 3
    if root and root.kind == "change" and re.search(
            r"\brenamed to\b|\bmoved to\b",
            f"{root.text} {(root.record.fields.get('message') if root.record else '')}", re.I):
        scores["schema_contract"] += 4
    if root and root.kind == "setting":
        # A setting that the failure contradicts is classified by what kind of setting it is.
        key = str((root.record.fields.get("key") if root.record else "") or "")
        if re.search(r"quota|capacity|retention|storage", key, re.I):
            scores["pipeline"] += 4
        elif re.search(r"cron|schedule|timezone|zone", key, re.I):
            scores["configuration_change"] += 4
        elif re.search(r"allow|cidr|network|firewall|egress|ingress|acl|trusted|scope|role|key|token", key, re.I):
            scores["auth_connectivity"] += 4
    (best, top), (second, runner) = scores.most_common(2)
    if top < 2:
        return "unclassified", None
    return best, second if runner >= 0.75 * top else None


def severity(case, verdict):
    if verdict["decision"] == "false_alarm":
        return "SEV4", ["No action is needed on the platform itself."], []
    reach = {}
    for node in sorted(case.origins):
        reach.update(case.graph.downstream(node))
    hit = [n for n in reach if not re.search(r"\.\w{1,5}$", n)]
    ends = [n for n in hit if not case.graph.children.get(n)]
    points, reasons = 0, []
    stopped = [a for a in case.anomalies if a.kind == "error" or a.kind == "metric" and a.after == 0 and a.before]
    silent = not stopped and any(a.kind in ("metric", "shape") for a in case.anomalies)
    if stopped and not verdict["healed"]:
        points += 2
        reasons.append("Work stopped: a step failed outright.")
    elif silent:
        points += 2
        reasons.append("Data is wrong without any step failing, so people may already be using it.")
    elif case.anomalies:
        points += 1
        reasons.append("The service is degraded.")
    if ends:
        points += 1
        reasons.append(f"It reaches the end of the chain: {', '.join(sorted(ends)[:3])}.")
    if len(hit) >= 4:
        points += 1
        reasons.append(f"{len(hit)} later steps or tables depend on the failing point.")
    if str(case.signal.severity or "").lower() in ("critical", "p1", "sev1", "page", "emergency"):
        points += 1
        reasons.append("The alert rule marks this as critical.")
    level = "SEV1" if points >= 5 else "SEV2" if points >= 3 else "SEV3" if points >= 2 else "SEV4"
    if not reasons:
        reasons = ["Too little evidence to judge the impact."]
    return level, reasons, sorted(hit)


def rising(case):
    """A series that climbed steadily across the window, with the first and last readings.

    This is what lets a false alarm say why it is one: the number is not wrong, it has grown.
    """
    m = case.measured()
    if not m:
        return None
    points = sorted((p for p in m["series"].points if p.time), key=lambda p: p.time)
    if len(points) < 5:
        return None
    values = [p.value for p in points]
    climbs = sum(1 for a, b in zip(values, values[1:]) if b >= a)
    if climbs < 0.8 * (len(values) - 1) or values[-1] <= values[0] * 1.2:
        return None
    days = max((points[-1].time - points[0].time).days, 1)
    return {"first": values[0], "last": values[-1], "days": days,
            "per_day": (values[-1] / values[0]) ** (1 / days) - 1,
            "start": points[0].time, "end": points[-1].time,
            "cites": [(points[0].source, points[0].locator, None), (points[-1].source, points[-1].locator, None)]}


def missing_evidence(case, root, verdict):
    store, gaps = case.store, []
    if not store.of("change"):
        gaps.append("No commit, deployment or audit history, so a triggering change can be neither found nor ruled out.")
    if not store.of("log"):
        gaps.append("No logs from any component.")
    elif case.healthy_until is None:
        gaps.append("No earlier healthy run to compare with, so 'abnormal' rests on the failure messages alone.")
    if not case.graph.parents:
        gaps.append("No configuration, SQL or lineage that shows what depends on what.")
    if case.signal.time is None:
        gaps.append("The signal has no timestamp.")
    if store.of("log") and case.graph.parents:
        up = {n for s in case.signal_nodes for n in case.graph.upstream(s)} & {n for n in case.graph.nodes if n in case.graph.parents}
        quiet = sorted(n for n in up if not re.search(r"[/.]", n) and n not in case.components and not any(
            x.entity.split(".")[0] == n for x in store.series))
        if quiet:
            gaps.append(f"No logs or measurements from {', '.join(quiet[:4])}, which the alerting component depends on.")
    if root and root.kind == "condition":
        gaps.append(f"Why {root.anomaly.entity or 'the failing component'} got into this state. Its own logs or status history around "
                    f"{root.anomaly.time:%Y-%m-%d %H:%M}Z would show it.")
    if root and root.kind == "source_change":
        gaps.append("Confirmation from the data provider that the change was intended.")
    if root and root.kind == "change" and not proven(root) and verdict["proof"] is None:
        gaps.append("Direct proof that this change produces this failure. Running the previous version on the same input would settle it.")
    if store.skipped:
        gaps.append(f"{len(store.skipped)} file(s) could not be read: {', '.join(n for n, _ in store.skipped[:5])}.")
    return gaps


def confidence(root, gaps, case, verdict):
    """The root cause's share of the total weight, reduced for thin evidence."""
    if verdict["proof"] is not None:
        return verdict["confidence"], "high" if verdict["confidence"] >= LIMITS["high"] else "medium"
    value = root.probability
    sources = {c[0] for t in root.tests if t.name != "model opinion" for c in t.cites} | {c[0] for c in root.cites}
    sources |= {c[0] for a in case.anomalies if case.at_origin(a) for c in a.cites}
    if len(sources) < 2:
        value *= 0.85
    if root.kind == "condition":
        value *= 0.85
    if root.kind == "change" and not proven(root):
        value *= 0.6  # right time and place, but nothing ties its content to the failure
    value *= 0.97 ** len(gaps)
    value = round(min(value, LIMITS["confidence_cap"]), 2)
    return value, "high" if value >= LIMITS["high"] else "medium" if value >= LIMITS["medium"] else "low"


def find_instructions(store):
    """Text in the evidence that tries to give orders. It is reported and never followed."""
    out = []
    for r in store.records:
        for pattern in INSTRUCTIONS:
            match = pattern.search(r.text)
            if match:
                out.append((r, match[0][:80]))
                break
    return out


def prior_incidents(case, root):
    """Past incidents with similar symptoms, and whether today's evidence supports the same cause."""
    now = tokens(case.signal.text + " " + case.symptom_text())
    cause_now = tokens((root.text + " " + root.title) if root else "") | now
    out = []
    for r in case.store.of("ticket"):
        words = tokens(r.text)
        alike = math.fsum(case.weight(t) for t in words & now)
        if alike < 0.8:
            continue
        match = re.search(r"root[ _]cause\W*[:=]?\s*(.+)", r.text, re.I)
        stated = (pick(r.fields, ("root_cause", "rca", "cause")) or (match[1] if match else "")).split(" resolution=")[0].strip()
        codes = set(re.findall(r"\b[45]\d\d\b", r.text)), set(re.findall(r"\b[45]\d\d\b", case.symptom_text()))
        clue = {t for t in tokens(stated) if t not in tokens(case.signal.text)}
        hits = sum(1 for t in clue if t in cause_now)
        clash = codes[0] and codes[1] and not codes[0] & codes[1]
        same = "supported" if clue and hits / len(clue) >= 0.5 and not clash else "not supported"
        out.append({"record": r, "similarity": round(alike, 2), "cause": stated[:200], "same_cause": same})
    return sorted(out, key=lambda p: -p["similarity"])[:3]
