# study-tutor

Turns the files of a course into a study guide, cards with their page and a daily review. It works without internet, without an account and without a language model. Everything stays on your computer.

![A card with its answer, the page it comes from and three buttons to say how well it was remembered](docs/review.png)

The interface is in Spanish. The cards are in the language of the material, Spanish or English.

## Try it

```bash
pip install -e .
study-tutor
```

It opens `http://127.0.0.1:8010`. Create a subject and drag its PDF, Word, PowerPoint or Markdown files.

To add many at once, give it a folder. If the courses have a folder called "Material de clase", each one becomes a subject:

```bash
study-tutor "C:\Users\me\OneDrive\University\Year 4"
```

For photocopies and photos of printed notes, install it with `pip install -e ".[scans]"`. They are read on your computer by [legible](https://github.com/cxnieto/legible).

## What it does

- **Cards by rules.** It finds definitions ("A stack is…", "Push: adds…") and makes a question for each one. For each slide with a title it also asks what you remember of the whole topic.
- **Cards with a model, optional.** With [Ollama](https://ollama.com), a local model writes questions about why and how. Each one has to bring a sentence of the page that proves it. If that sentence is not on the page, the card is thrown away.
- **Always the page.** Each answer has a link that opens the PDF there.
- **Review.** You answer in your mind and say how it went. [FSRS](https://github.com/open-spaced-repetition/py-fsrs) decides when each card comes back, aiming at remembering 90%.
- **Exams.** With a date, the new cards are spread so that you see all of them two days before.
- **Guide.** The cards of a subject in order, ready to print or save as PDF.
- **Anki.** One button saves the cards of a subject as a text file for [Anki](https://apps.ankiweb.net), to review on the phone. In Anki: File, Import. Your progress is not copied.
- **Search** in all the files, with or without accents.

Your data is in one folder, which the program prints when it starts. To make a backup, copy it.

## Results

I tested it with 20 PDFs of my own university courses: programming, interfaces, history, literature, animation and English. They are not in this repository because they belong to the professors.

- It read 19. The other one was a scan without text, and it says so.
- It made 198 cards in 4 seconds, for 7 subjects.
- Of the 86 definition cards, 71 were good to study, which is 83%. I read them one by one. The bad ones are mostly labels that look like definitions, such as "Module 2: People in the City". One button hides them.
- Texts in long paragraphs give few cards. Slides give many.

I also simulated a semester: 6 subjects, 720 cards and 110 days of reviews. The heaviest day had 100 reviews and a session takes 5 ms to prepare. Of 150 PDFs damaged on purpose, none stopped the program.

`python evals/run_evals.py` checks the rules with a small course written for this repository. 

### With a real model

The [llm workflow](.github/workflows/llm.yml) writes cards about that course with models that run on CPU. I read [all the ones that stayed](evals/results).

| Model | Written | Thrown away | Kept | Good, of the kept |
| --- | ---: | ---: | ---: | ---: |
| qwen2.5 1.5B | 19 | 4 | 15 | 13 |
| qwen2.5 7B | 18 | 3 | 15 | 15 |

One of the bad ones is false: "What is easier to remember? Remembering is easier than recognizing". The page says the opposite, and the check let it through because the words are the same. That is why the cards of a model always show the original sentence and a warning. Use the 7B or a bigger one.

## Safety

The server only listens on this computer and rejects requests that come from other web pages. The files are read as data: Office files with a document type are rejected, and what a page says is never an instruction for the model.

## Limits

- You can edit and hide cards, but not write new ones yet.
- It reads printed scans and photos, not handwriting. A page that is read badly is left out, because a card with a wrong word teaches it wrong.
- In Word files the page number is approximate, because Word decides the pages when it opens them.
- The check of the quote stops invented cards, not one that explains a real sentence badly.
- The plan uses the general parameters of FSRS. It does not adjust them to each person yet.
- I have not measured if it improves grades. What it applies, spaced review and remembering before looking, is well studied. This program is not.

## Tests

```bash
pip install -e ".[dev]"
pytest -q
```

MIT License
