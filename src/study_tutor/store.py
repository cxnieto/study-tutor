"""Subjects, documents, cards and reviews in one SQLite file. FSRS decides when each card comes back."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import shutil
import sqlite3
import threading
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from fsrs import Card as Memory
from fsrs import Rating, Scheduler

from .cards import Card, by_rules, plain
from .extract import KINDS, Page, Unreadable, read

SCHEMA = """
CREATE TABLE IF NOT EXISTS subjects (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, exam TEXT);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY, subject INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE, name TEXT NOT NULL,
    hash TEXT NOT NULL, pages INTEGER NOT NULL, UNIQUE (subject, name)
);
CREATE TABLE IF NOT EXISTS cards (
    id INTEGER PRIMARY KEY, subject INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    document INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE, page INTEGER NOT NULL,
    question TEXT NOT NULL, same TEXT NOT NULL, answer TEXT NOT NULL, quote TEXT NOT NULL, source TEXT NOT NULL,
    topic TEXT NOT NULL, memory TEXT, due TEXT, hidden INTEGER NOT NULL DEFAULT 0, UNIQUE (subject, same)
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY, card INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE, at TEXT NOT NULL,
    rating INTEGER NOT NULL, before TEXT, first INTEGER NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS texts USING fts5(
    text, document UNINDEXED, page UNINDEXED, tokenize = 'unicode61 remove_diacritics 2'
);
CREATE INDEX IF NOT EXISTS cards_due ON cards (subject, due);
"""
RATINGS = {"no": Rating.Again, "almost": Rating.Hard, "yes": Rating.Good}
NEW_PER_DAY = 20
MOST_NEW = 40


class Stale(Exception):
    """The card was already answered, by a double click or in another window."""


class Store:
    def __init__(self, folder: Path, now=lambda: datetime.now(UTC), fuzz: bool = True):
        self.folder, self.now = folder, now
        self.files = folder / "files"
        self.files.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(folder / "study.db", check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(SCHEMA)
        self._lock = threading.RLock()
        self._fsrs = Scheduler(learning_steps=(), relearning_steps=(), enable_fuzzing=fuzz)

    def _run(self, sql: str, *values) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, values)]

    def _one(self, sql: str, *values) -> dict:
        rows = self._run(sql, *values)
        if not rows:
            raise KeyError("no existe")
        return rows[0]

    def today(self) -> date:
        """The day changes at 4 in the morning, because who studies at 1 has not finished the day."""
        return (self.now().astimezone() - timedelta(hours=4)).date()

    def _end_of_today(self) -> str:
        tomorrow = datetime.combine(self.today() + timedelta(days=1), datetime.min.time()).astimezone()
        return (tomorrow + timedelta(hours=4)).astimezone(UTC).isoformat()

    def _start_of_today(self) -> str:
        start = datetime.combine(self.today(), datetime.min.time()).astimezone()
        return (start + timedelta(hours=4)).astimezone(UTC).isoformat()

    def subject(self, name: str) -> int:
        name = " ".join(name.split())[:80]
        if not name:
            raise ValueError("la materia necesita un nombre")
        self._run("INSERT INTO subjects (name) VALUES (?) ON CONFLICT DO NOTHING", name)
        return self._one("SELECT id FROM subjects WHERE name = ?", name)["id"]

    def set_exam(self, subject: int, day: str | None) -> None:
        self._one("SELECT id FROM subjects WHERE id = ?", subject)
        self._run(
            "UPDATE subjects SET exam = ? WHERE id = ?", date.fromisoformat(day).isoformat() if day else None, subject
        )

    def delete_subject(self, subject: int) -> None:
        with self._lock:
            for d in self._run("SELECT id FROM documents WHERE subject = ?", subject):
                self._run("DELETE FROM texts WHERE document = ?", d["id"])
                shutil.rmtree(self.files / str(d["id"]), ignore_errors=True)
            self._run("DELETE FROM subjects WHERE id = ?", subject)

    def add(self, subject: int, path: Path, name: str | None = None) -> dict:
        """Reads a file and makes its cards. Adding a new version keeps what you already know of it."""
        name = Path(name or path.name).name
        if Path(name).suffix.lower() not in KINDS:
            raise Unreadable(f"{name}: solo se leen archivos {', '.join(sorted(KINDS))}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        old = self._run("SELECT * FROM documents WHERE subject = ? AND name = ?", subject, name)
        if old and old[0]["hash"] == digest:
            return {"document": old[0]["id"], "pages": old[0]["pages"], "cards": 0, "repeated": True}
        pages = read(path)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._run(
                    "INSERT INTO documents (subject, name, hash, pages) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT DO UPDATE SET hash = excluded.hash, pages = excluded.pages",
                    subject,
                    name,
                    digest,
                    max(p.number for p in pages),
                )
                doc = self._one("SELECT id FROM documents WHERE subject = ? AND name = ?", subject, name)["id"]
                self._run("DELETE FROM texts WHERE document = ?", doc)
                for p in pages:
                    self._run("INSERT INTO texts VALUES (?, ?, ?)", p.text, doc, p.number)
                self._run("DELETE FROM cards WHERE document = ? AND memory IS NULL", doc)
                made = self._keep(subject, doc, by_rules(pages))
                (self.files / str(doc)).mkdir(exist_ok=True)
                shutil.copyfile(path, self.files / str(doc) / name)
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return {"document": doc, "pages": len(pages), "cards": made, "repeated": False}

    def _keep(self, subject: int, document: int, cards: Iterable[Card]) -> int:
        before = self._db.total_changes
        for c in cards:
            self._run(
                "INSERT INTO cards (subject, document, page, question, same, answer, quote, source, topic) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                *(subject, document, c.page, c.question, plain(c.question), c.answer, c.quote, c.source, c.topic),
            )
        return self._db.total_changes - before

    def add_cards(self, document: int, cards: Iterable[Card]) -> int:
        with self._lock:
            subject = self._one("SELECT subject FROM documents WHERE id = ?", document)["subject"]
            return self._keep(subject, document, cards)

    def pages(self, document: int) -> list[Page]:
        rows = self._run("SELECT page, text FROM texts WHERE document = ? ORDER BY CAST(page AS INTEGER)", document)
        return [Page(int(r["page"]), tuple(r["text"].split("\n"))) for r in rows]

    def file(self, document: int) -> Path:
        d = self._one("SELECT id, name FROM documents WHERE id = ?", document)
        return self.files / str(d["id"]) / d["name"]

    def new_today(self, subject: dict) -> int:
        """New cards to see today: 20 between the subjects without an exam. With one, the rest ends two days before."""
        args = (subject["id"], self._start_of_today())
        seen = self._one(
            "SELECT COUNT(*) AS n FROM reviews r JOIN cards c ON c.id = r.card "
            "WHERE c.subject = ? AND r.at >= ? AND r.first",
            *args,
        )["n"]
        left = self._one(
            "SELECT COUNT(*) AS n FROM cards WHERE subject = ? AND memory IS NULL AND NOT hidden", subject["id"]
        )["n"]
        others = self._one(
            "SELECT COUNT(DISTINCT c.subject) AS n FROM cards c JOIN subjects s ON s.id = c.subject "
            "WHERE NOT c.hidden AND (s.exam IS NULL OR s.exam < ?) AND (c.memory IS NULL OR c.id IN "
            "(SELECT card FROM reviews WHERE first AND at >= ?))",
            self.today().isoformat(),
            self._start_of_today(),
        )["n"]
        goal = math.ceil(NEW_PER_DAY / max(1, others))
        if subject["exam"]:
            days = (date.fromisoformat(subject["exam"]) - self.today()).days
            if days >= 0:
                goal = min(MOST_NEW, math.ceil((left + seen) / max(1, days - 2)))
        return min(left, max(0, goal - seen))

    def subjects(self) -> list[dict]:
        out = []
        for s in self._run("SELECT * FROM subjects ORDER BY name"):
            count = self._one(
                "SELECT COUNT(*) AS cards, COALESCE(SUM(memory IS NOT NULL), 0) AS started, "
                "COALESCE(SUM(due < ?), 0) AS due FROM cards WHERE subject = ? AND NOT hidden",
                self._end_of_today(),
                s["id"],
            )
            docs = self._run("SELECT id, name, pages FROM documents WHERE subject = ? ORDER BY name", s["id"])
            out.append(
                s | count | {"new": self.new_today(s), "documents": docs, "remembered": self.remembered(s["id"])}
            )
        return out

    def remembered(self, subject: int, days: int = 0) -> float | None:
        """The part of the cards already started that FSRS expects you to remember in some days."""
        when = self.now() + timedelta(days=days)
        rows = self._run("SELECT memory FROM cards WHERE subject = ? AND memory IS NOT NULL AND NOT hidden", subject)
        values = [self._fsrs.get_card_retrievability(Memory.from_dict(json.loads(r["memory"])), when) for r in rows]
        return sum(values) / len(values) if values else None

    def session(self, subject: int | None = None, limit: int = 30) -> list[dict]:
        """Reviews first and then new cards, mixing the subjects: it is harder, and that is why it works better."""
        wanted = [s for s in self._run("SELECT * FROM subjects ORDER BY id") if subject in (None, s["id"])]
        fields = (
            "SELECT c.id, c.subject, s.name AS subject_name, c.document, d.name AS document_name, c.page, c.question, "
            "c.answer, c.quote, c.source, c.topic, c.due, c.memory IS NULL AS new FROM cards c "
            "JOIN subjects s ON s.id = c.subject JOIN documents d ON d.id = c.document "
            "WHERE c.subject = ? AND NOT c.hidden "
        )
        due, new = [], []
        for s in wanted:
            due.append(self._run(fields + "AND c.due < ? ORDER BY c.due LIMIT ?", s["id"], self._end_of_today(), limit))
            new.append(self._run(fields + "AND c.memory IS NULL ORDER BY c.id LIMIT ?", s["id"], self.new_today(s)))
        return (_mixed(due) + _mixed(new))[:limit]

    def review(self, card: int, answer: str, seen: str | None = None) -> dict:
        """`seen` is the due date that the card had on the screen. If it has changed, it was already answered."""
        rating = RATINGS[answer]
        with self._lock:
            row = self._one("SELECT memory, due FROM cards WHERE id = ?", card)
            if row["due"] != seen:
                raise Stale
            memory = (
                Memory.from_dict(json.loads(row["memory"])) if row["memory"] else Memory(card_id=card, due=self.now())
            )
            after, _ = self._fsrs.review_card(memory, rating, self.now())
            self._db.execute("BEGIN IMMEDIATE")
            self._run(
                "INSERT INTO reviews (card, at, rating, before, first) VALUES (?, ?, ?, ?, ?)",
                *(card, self.now().isoformat(), rating.value, row["memory"], row["memory"] is None),
            )
            due = after.due.astimezone(UTC).isoformat()
            self._run("UPDATE cards SET memory = ?, due = ? WHERE id = ?", json.dumps(after.to_dict()), due, card)
            self._db.execute("COMMIT")
        return {"due": due, "days": max(1, round((after.due - self.now()).total_seconds() / 86400))}

    def undo(self) -> int | None:
        with self._lock:
            last = self._run("SELECT * FROM reviews ORDER BY id DESC LIMIT 1")
            if not last:
                return None
            r = last[0]
            due = None
            if r["before"]:
                due = Memory.from_dict(json.loads(r["before"])).due.astimezone(UTC).isoformat()
            self._db.execute("BEGIN IMMEDIATE")
            self._run("UPDATE cards SET memory = ?, due = ? WHERE id = ?", r["before"], due, r["card"])
            self._run("DELETE FROM reviews WHERE id = ?", r["id"])
            self._db.execute("COMMIT")
            return r["card"]

    def edit(
        self, card: int, question: str | None = None, answer: str | None = None, hidden: bool | None = None
    ) -> None:
        old = self._one("SELECT question, answer, hidden FROM cards WHERE id = ?", card)
        question, answer = (question or old["question"]).strip(), (answer or old["answer"]).strip()
        hide = old["hidden"] if hidden is None else int(hidden)
        values = (question, plain(question), answer, hide, card)
        try:
            self._run("UPDATE cards SET question = ?, same = ?, answer = ?, hidden = ? WHERE id = ?", *values)
        except sqlite3.IntegrityError as e:
            raise ValueError("ya hay otra tarjeta con esa pregunta en la materia") from e

    def delete_document(self, document: int) -> None:
        self._one("SELECT id FROM documents WHERE id = ?", document)
        with self._lock:
            self._run("DELETE FROM texts WHERE document = ?", document)
            self._run("DELETE FROM documents WHERE id = ?", document)
        shutil.rmtree(self.files / str(document), ignore_errors=True)

    def search(self, text: str, subject: int | None = None, limit: int = 12) -> list[dict]:
        words = plain(text).split()
        if not words:
            return []
        query = " ".join(f'"{w}"*' for w in words[:12])
        return self._run(
            "SELECT p.document, CAST(p.page AS INTEGER) AS page, d.name, s.name AS subject, "
            "snippet(texts, 0, char(2), char(3), '…', 28) AS text "
            "FROM texts p JOIN documents d ON d.id = p.document JOIN subjects s ON s.id = d.subject "
            "WHERE texts MATCH ? AND (? IS NULL OR s.id = ?) ORDER BY rank LIMIT ?",
            *(query, subject, subject, limit),
        )

    def guide(self, subject: int) -> dict:
        s = self._one("SELECT * FROM subjects WHERE id = ?", subject)
        docs = self._run("SELECT id, name, pages FROM documents WHERE subject = ? ORDER BY name", subject)
        for d in docs:
            d["cards"] = self._run(
                "SELECT id, page, question, answer, source, topic, memory IS NOT NULL AS started FROM cards "
                "WHERE document = ? AND NOT hidden ORDER BY page, id",
                d["id"],
            )
        hidden = self._run("SELECT id, question FROM cards WHERE subject = ? AND hidden ORDER BY id", subject)
        return s | {"documents": docs, "hidden": hidden}

    def anki(self, subject: int) -> tuple[str, str]:
        """The cards of a subject as a text file that Anki imports. Your progress stays here."""
        s, out = self.guide(subject), io.StringIO()
        name = " ".join(s["name"].split())
        out.write(f"#separator:tab\n#html:false\n#deck:{name}\n")
        rows = csv.writer(out, delimiter="\t", lineterminator="\n")
        for d in s["documents"]:
            for c in d["cards"]:
                rows.writerow([c["question"], f"{c['answer']}\n\n{d['name']}, p. {c['page']}"])
        return name, out.getvalue()

    def progress(self, days: int = 30) -> dict:
        since = (self.now() - timedelta(days=days)).isoformat()
        rows = self._run("SELECT at, rating, first FROM reviews WHERE at >= ?", since)
        done: dict[str, int] = {}
        for r in rows:
            day = (datetime.fromisoformat(r["at"]).astimezone() - timedelta(hours=4)).date().isoformat()
            done[day] = done.get(day, 0) + 1
        again = [r["rating"] > 1 for r in rows if not r["first"]]
        coming: dict[str, int] = {}
        for r in self._run("SELECT due FROM cards WHERE due IS NOT NULL AND NOT hidden"):
            day = (datetime.fromisoformat(r["due"]).astimezone() - timedelta(hours=4)).date()
            day = max(day, self.today()).isoformat()
            coming[day] = coming.get(day, 0) + 1
        week = [(self.today() + timedelta(days=i)).isoformat() for i in range(14)]
        past = [(self.today() - timedelta(days=i)).isoformat() for i in range(13, -1, -1)]
        return {
            "remembered": sum(again) / len(again) if again else None,
            "reviews": len(rows),
            "done": [{"day": d, "n": done.get(d, 0)} for d in past],
            "coming": [{"day": d, "n": coming.get(d, 0)} for d in week],
        }

    def close(self) -> None:
        with self._lock:
            self._db.close()


def _mixed(lists: list[list[dict]]) -> list[dict]:
    out = []
    lists = [x[:] for x in lists if x]
    while lists:
        for x in lists:
            out.append(x.pop(0))
        lists = [x for x in lists if x]
    return out
