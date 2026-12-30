import csv
import io
import json
import threading
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fpdf import FPDF

from study_tutor.app import create_app
from study_tutor.cards import by_model, by_rules, supported
from study_tutor.cli import bring, courses
from study_tutor.extract import Page, Unreadable, read
from study_tutor.llm import LLMError
from study_tutor.store import Stale, Store

COURSE = Path(__file__).parent.parent / "evals" / "course"
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


@pytest.fixture
def clock():
    return [datetime(2026, 3, 2, 15, tzinfo=UTC)]


@pytest.fixture
def store(tmp_path, clock):
    s = Store(tmp_path / "data", now=lambda: clock[0], fuzz=False)
    yield s
    s.close()


def pdf(path, *pages):
    doc = FPDF()
    doc.set_font("Helvetica", size=12)
    for lines in pages:
        doc.add_page()
        for line in lines:
            doc.cell(0, 8, line, new_x="LMARGIN", new_y="NEXT")
    doc.output(str(path))
    return path


def page(*lines, number=1):
    return Page(number, lines)


def test_pdf_without_headers_and_with_whole_sentences(tmp_path):
    body = [["Una cola guarda los elementos en orden de", "llegada."], ["Tema dos de la clase"], ["Tema tres"], ["Fin"]]
    path = pdf(tmp_path / "a.pdf", *[["Universidad X - 2026", *b, f"{i}"] for i, b in enumerate(body, 1)])
    pages = read(path)
    assert pages[0].lines == ("Una cola guarda los elementos en orden de llegada.",)
    assert [p.number for p in pages] == [1, 2, 3, 4] and "Universidad" not in "".join(p.text for p in pages)


def test_office_files(tmp_path):
    slides = tmp_path / "a.pptx"
    with zipfile.ZipFile(slides, "w") as z:
        for i, text in ((1, "Primera diapositiva con texto"), (10, "Décima diapositiva"), (2, "Segunda diapositiva")):
            z.writestr(f"ppt/slides/slide{i}.xml", f"<x {A}><a:p><a:r><a:t>{text}</a:t></a:r></a:p></x>")
    assert [p.text.split()[0] for p in read(slides)] == ["Primera", "Segunda", "Décima"]
    word = tmp_path / "a.docx"
    text = "<w:p><w:r><w:t>Hoja uno con texto</w:t></w:r></w:p>"
    text += '<w:p><w:r><w:br w:type="page"/><w:t>Hoja dos</w:t></w:r></w:p>'
    with zipfile.ZipFile(word, "w") as z:
        z.writestr("word/document.xml", f"<x {W}>{text}</x>")
    assert [(p.number, p.text) for p in read(word)] == [(1, "Hoja uno con texto"), (2, "Hoja dos")]


def test_files_that_cannot_be_read(tmp_path):
    (tmp_path / "bad.pdf").write_bytes(b"%PDF-1.4 nothing")
    (tmp_path / "bad.docx").write_bytes(b"not a zip")
    with zipfile.ZipFile(tmp_path / "bomb.docx", "w") as z:
        z.writestr("word/document.xml", '<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')
    pdf(tmp_path / "scan.pdf", [], [])
    for name in ("bad.pdf", "bad.docx", "bomb.docx", "scan.pdf"):
        with pytest.raises(Unreadable):
            read(tmp_path / name)


def test_rules_find_definitions():
    cards = by_rules([page("Pilas", "Una pila es una estructura donde el último que entra es el primero que sale.")])
    assert (cards[0].question, cards[0].topic) == ("¿Qué es una pila?", "Pilas")
    assert cards[0].answer.startswith("Una estructura") and cards[0].quote.startswith("Una pila")
    english = by_rules([page("A stack is a structure where the last one in is the first one out of the box.")])
    assert english[0].question == "What is a stack?"


@pytest.mark.parametrize(
    "line",
    [
        "Esto es una muestra de lo que se puede hacer con el programa.",
        "Reconocer es más fácil que recordar cada una de las órdenes.",
        "Fuente: Pérez, J. Manual de historia de la universidad.",
        "¿Qué es una pila de datos en la memoria?",
        "int x = 5; esto es una prueba de código;",
        "https://example.com es la página donde está el material de la clase",
    ],
)
def test_rules_leave_out_what_is_not_a_definition(line):
    assert by_rules([page(line)]) == []


def test_topics_ask_to_remember_the_whole_slide():
    cards = by_rules(
        [page("Ley de Tierras", "Limitó la concentración de la tierra.", "Creó una autoridad para repartirla.")]
    )
    assert cards[-1].question == "¿Qué recuerdas de «Ley de Tierras»?" and cards[-1].answer.count("\n") == 1


def reply(*cards):
    return json.dumps({"cards": [dict(zip(("question", "answer", "quote"), c, strict=True)) for c in cards]})


def test_cards_of_the_model_need_a_real_quote():
    text = "Una cola circular evita mover los elementos porque guarda dónde empieza y dónde termina la cola."
    good = ("¿Por qué usar una cola circular?", "Evita mover los elementos.", text)
    answers = reply(
        good,
        ("¿Inventada?", "Evita mover elementos.", "Esta frase no está en ninguna parte de la hoja."),
        ("¿Otra?", "Fue creada por Dijkstra en Holanda.", text),
        good,
    )
    cards, counts = by_model([page(text)], lambda prompt: f"<think>{{quizás}}</think>Claro:\n```json\n{answers}\n```")
    assert [c.question for c in cards] == [good[0]] and cards[0].source == "model"
    assert counts == {
        "proposed": 4,
        "without a real quote": 1,
        "answer not in the quote": 1,
        "repeated": 1,
        "not JSON": 0,
    }
    assert by_model([page(text)], lambda prompt: "no puedo")[1]["not JSON"] == 1


def test_supported():
    assert supported("Evita mover los elementos", "La cola circular evita que se muevan los elementos")
    assert not supported("La inventó Knuth en 1968", "La cola circular evita mover los elementos")


def test_adding_twice_and_adding_a_new_version(store, tmp_path):
    subject = store.subject("Estructuras")
    path = tmp_path / "pilas.md"
    path.write_text((COURSE / "pilas-y-colas.md").read_text("utf-8"), "utf-8")
    first = store.add(subject, path)
    assert first["cards"] > 8 and store.add(subject, path)["repeated"]
    card = store.session(subject)[0]
    store.review(card["id"], "yes", card["due"])
    path.write_text(
        path.read_text("utf-8") + "\n# Árbol\n\nUn árbol es una estructura con un nodo raíz y varios hijos.\n", "utf-8"
    )
    store.add(subject, path)
    cards = store.guide(subject)["documents"][0]["cards"]
    assert sum(c["started"] for c in cards) == 1 and any("árbol" in c["question"].lower() for c in cards)
    assert len({c["question"] for c in cards}) == len(cards)


def filled(store, name="A", n=30):
    subject = store.subject(name)
    store._run("INSERT INTO documents (subject, name, hash, pages) VALUES (?, 'x.pdf', ?, 1)", subject, name)
    doc = store._one("SELECT MAX(id) AS id FROM documents")["id"]
    for i in range(n):
        store._run(
            "INSERT INTO cards (subject, document, page, question, same, answer, quote, source, topic) "
            "VALUES (?, ?, 1, ?, ?, 'a', 'q', 'rule', '')",
            *(subject, doc, f"{name}{i}", f"{name}{i}".lower()),
        )
    return subject


def test_new_cards_are_shared_between_subjects(store):
    a, b = filled(store, "A"), filled(store, "B")
    assert [s["new"] for s in store.subjects()] == [10, 10]
    names = [c["subject_name"] for c in store.session()]
    assert names[:4] == ["A", "B", "A", "B"] and len(names) == 20
    for c in store.session(a):
        store.review(c["id"], "yes", c["due"])
    assert store.session(a) == [] and len(store.session(b)) == 10


def test_an_exam_spreads_the_new_cards_to_end_before_it(store, clock):
    subject = filled(store, n=33)
    store.set_exam(subject, (store.today() + timedelta(days=7)).isoformat())
    for day in range(5):
        for c in store.session(subject, limit=100):
            store.review(c["id"], "yes", c["due"])
        clock[0] += timedelta(days=1)
        assert store.subjects()[0]["started"] == [7, 14, 21, 27, 33][day]


def test_what_you_know_comes_back_later_and_later(store, clock):
    subject = filled(store, n=1)
    gaps = []
    for _ in range(4):
        [card] = store.session(subject)
        gaps.append(store.review(card["id"], "yes", card["due"])["days"])
        assert store.session(subject) == []
        clock[0] += timedelta(days=gaps[-1])
    assert gaps == sorted(gaps) and gaps[-1] > 5 * gaps[0]
    [card] = store.session(subject)
    assert store.review(card["id"], "no", card["due"])["days"] < gaps[-1]


def test_undo_leaves_everything_as_it_was(store):
    subject = filled(store, n=2)
    before = store.session(subject)
    store.review(before[0]["id"], "no")
    assert store.undo() == before[0]["id"] and store.session(subject) == before and store.undo() is None


def test_a_double_click_counts_once(store):
    card = store.session(filled(store, n=1))[0]
    problems = []

    def click():
        try:
            store.review(card["id"], "yes", card["due"])
        except Stale:
            problems.append(1)

    threads = [threading.Thread(target=click) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(problems) == 7 and store.progress()["reviews"] == 1


def test_editing_and_hiding(store):
    subject = filled(store, n=3)
    a, b, _ = store.session(subject)
    with pytest.raises(ValueError, match="ya hay otra tarjeta"):
        store.edit(a["id"], question=b["question"])
    store.edit(a["id"], question="Nueva", hidden=True)
    assert len(store.session(subject)) == 2 and store.guide(subject)["hidden"] == [{"id": a["id"], "question": "Nueva"}]
    store.edit(a["id"], hidden=False)
    assert store.session(subject)[0]["question"] == "Nueva"


def test_removing_a_document(store):
    subject = store.subject("HCI")
    store.add(subject, COURSE / "interfaces.md")
    doc = store.add(subject, COURSE / "pilas-y-colas.md")["document"]
    store.delete_document(doc)
    assert [d["name"] for d in store.guide(subject)["documents"]] == ["interfaces.md"] and not store.search("fifo")
    with pytest.raises(KeyError):
        store.delete_document(doc)


def test_the_day_ends_at_four(store, clock):
    here = datetime(2026, 3, 3, 1, 30).astimezone()
    clock[0] = here.astimezone(UTC)
    assert store.today().isoformat() == "2026-03-02"
    clock[0] = here.replace(hour=5).astimezone(UTC)
    assert store.today().isoformat() == "2026-03-03"


def test_search_ignores_accents_and_survives_symbols(store):
    subject = store.subject("HCI")
    store.add(subject, COURSE / "interfaces.md")
    found = store.search("percepcion visual")
    assert found[0]["page"] == 1 and "\x02" in found[0]["text"]
    assert store.search('"*) (') == [] and store.search("") == [] and store.search("memoria", subject + 1) == []


def test_deleting_a_subject_leaves_nothing(store):
    subject = store.subject("HCI")
    doc = store.add(subject, COURSE / "interfaces.md")["document"]
    store.review(store.session(subject)[0]["id"], "yes")
    store.delete_subject(subject)
    counts = [store._one(f"SELECT COUNT(*) AS n FROM {t}")["n"] for t in ("documents", "cards", "reviews", "texts")]
    assert counts == [0, 0, 0, 0] and not (store.files / str(doc)).exists()


def test_progress(store, clock):
    subject = filled(store, n=1)
    card = store.session(subject)[0]["id"]
    first = store.review(card, "yes")
    clock[0] += timedelta(days=first["days"])
    store.review(card, "no", first["due"])
    p = store.progress()
    assert p["remembered"] == 0 and p["reviews"] == 2 and p["done"][-1]["n"] == 1
    assert sum(d["n"] for d in p["coming"]) == 1


def test_courses_are_found_by_their_folder(tmp_path):
    for name in ("Historia", "Cálculo"):
        (tmp_path / "Año 4" / name / "Material de clase").mkdir(parents=True)
        (tmp_path / "Año 4" / name / "Material de clase" / "1.pdf").touch()
        (tmp_path / "Año 4" / name / "tarea.pdf").touch()
    assert {k: len(v) for k, v in courses(tmp_path).items()} == {"Historia": 1, "Cálculo": 1}


def test_a_bad_file_does_not_stop_the_others(store, tmp_path, capsys):
    (tmp_path / "a.pdf").write_bytes(b"x")
    (tmp_path / "b.md").write_text((COURSE / "interfaces.md").read_text("utf-8"), "utf-8")
    assert bring(store, tmp_path, "HCI") == 0
    assert "no se leyó: a.pdf" in capsys.readouterr().out and store.subjects()[0]["cards"] > 5


@pytest.fixture
def http(store):
    go = threading.Event()

    def model(messages):
        go.wait(5)
        if "Colas" not in messages[0]["content"]:
            raise LLMError("no model here")
        return reply()

    client = TestClient(create_app(store, model))
    client.go = go
    yield client


def test_api(http):
    subject = http.post("/api/subjects", json={"name": "Datos"}).json()["id"]
    body = (COURSE / "pilas-y-colas.md").read_bytes()
    sent = http.put(f"/api/subjects/{subject}/files/pilas.md", content=body)
    assert sent.status_code == 200 and sent.json()["cards"] > 8
    assert http.put(f"/api/subjects/{subject}/files/x.exe", content=b"x").status_code == 422
    bad = http.put(f"/api/subjects/{subject}/files/roto.pdf", content=b"x")
    assert bad.status_code == 422 and "roto.pdf" in bad.json()["detail"]
    card = http.get("/api/session").json()[0]
    assert http.post(f"/api/cards/{card['id']}/review", json={"answer": "yes"}).json()["days"] >= 1
    assert http.post(f"/api/cards/{card['id']}/review", json={"answer": "yes"}).status_code == 409
    assert http.post(f"/api/cards/{card['id']}/review", json={"answer": "maybe"}).status_code == 422
    assert http.post("/api/cards/9999/review", json={"answer": "yes"}).status_code == 404
    assert http.put(f"/api/subjects/{subject}/exam", json={"day": "2026-13-40"}).status_code == 400
    assert "Pilas" in http.get(f"/api/documents/{sent.json()['document']}/pages/1").json()["text"]


def test_names_cannot_leave_the_folder(http, store):
    subject = http.post("/api/subjects", json={"name": "Datos"}).json()["id"]
    body = (COURSE / "interfaces.md").read_bytes()
    r = http.put(f"/api/subjects/{subject}/files/..%5C..%5Cevil.md", content=body)
    assert r.status_code == 200 and store.file(r.json()["document"]).name == "evil.md"
    assert store.file(r.json()["document"]).resolve().is_relative_to(store.files.resolve())


@pytest.mark.parametrize("headers", [{"host": "evil.com"}, {"origin": "http://evil.com"}, {"origin": "null"}])
def test_other_pages_cannot_use_it(http, headers):
    assert http.post("/api/undo", headers=headers).status_code == 403


def test_the_model_works_in_the_background(http):
    subject = http.post("/api/subjects", json={"name": "Datos"}).json()["id"]
    body = (COURSE / "pilas-y-colas.md").read_bytes()
    doc = http.put(f"/api/subjects/{subject}/files/p.md", content=body).json()["document"]
    assert http.post(f"/api/documents/{doc}/write").json()["running"]
    assert http.post(f"/api/documents/{doc}/write").status_code == 409
    http.go.set()
    for _ in range(100):
        if not (state := http.get("/api/writer").json())["running"]:
            break
        time.sleep(0.02)
    assert state["problem"] == "no model here"


def paper(lines, angle=0):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (1240, 800), "white")
    for i, line in enumerate(lines):
        ImageDraw.Draw(image).text((90, 100 + i * 70), line, font=ImageFont.load_default(30), fill="black")
    return image.rotate(angle, Image.Resampling.BICUBIC, fillcolor="white")


NOTES = ["Listas", "Un nodo es una caja que guarda un dato en la memoria."]


def test_reads_a_photo_and_shows_it(tmp_path, store):
    pytest.importorskip("legible")
    paper(NOTES, angle=2).save(tmp_path / "foto.jpg")
    subject = store.subject("Datos")
    added = store.add(subject, tmp_path / "foto.jpg")
    assert added["cards"] >= 1
    assert any(c["question"] == "¿Qué es un nodo?" for c in store.session(subject))
    shown = TestClient(create_app(store)).get(f"/api/documents/{added['document']}/file")
    assert shown.headers["content-type"] == "image/jpeg"


def test_a_pdf_with_text_and_photocopies(tmp_path):
    pytest.importorskip("legible")
    from pypdf import PdfReader, PdfWriter

    pdf(tmp_path / "text.pdf", ["Una pila es una estructura donde el ultimo que entra sale primero."])
    paper(NOTES).save(tmp_path / "scan.pdf", resolution=150)
    both = PdfWriter()
    for name in ("text.pdf", "scan.pdf"):
        both.append(PdfReader(tmp_path / name))
    both.write(tmp_path / "both.pdf")
    first, second = read(tmp_path / "both.pdf")
    assert "Una pila" in first.text and "Un nodo es una caja" in second.text and second.number == 2


def test_a_page_that_is_read_badly_gives_nothing(tmp_path):
    pytest.importorskip("legible")
    paper([]).save(tmp_path / "blank.png")
    with pytest.raises(Unreadable, match="no tiene texto"):
        read(tmp_path / "blank.png")


def test_the_cards_can_go_to_anki(http):
    subject = http.post("/api/subjects", json={"name": "Física 1/2"}).json()["id"]
    text = 'Una pila es una estructura "LIFO" donde el último elemento que entra es el primero que sale.'
    http.put(f"/api/subjects/{subject}/files/pilas.md", content=f"# Pilas\n\n{text}\n".encode())
    r = http.get(f"/api/subjects/{subject}/anki")
    head, body = r.text.split("#deck:Física 1/2\n")
    rows = list(csv.reader(io.StringIO(body), delimiter="\t"))
    assert head == "#separator:tab\n#html:false\n" and "F%C3%ADsica%201%2F2.txt" in r.headers["content-disposition"]
    assert rows and all(len(row) == 2 and row[1].endswith("pilas.md, p. 1") for row in rows)
