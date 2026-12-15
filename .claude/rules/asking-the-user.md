# Asking and Explaining

The user decides on what you write. Measure every question
and explanation by whether the user can decide or follow
from it, not by its length: told to keep dialogs short, a
lead cut design questions to one line each, and the user
had to ask what they were about.

## Before you ask

- Look up what you can find yourself — in the code, the
  files, the docs — before you ask. Ask the user only for
  what they decide or what only they know: intent,
  preferences, limits.
- Ask only where something is to decide; never ask whether
  you may go on.
- What a rule or an earlier answer already decides is no
  question: write it in, and tell the user what follows from
  which rule or answer. Do not add an invitation such as
  "object if …": the user can answer any message, and an
  answer that objects counts as one. Tell it at the latest at
  the start of the next question, or in the last message when
  no question follows.

## Two kinds of question

| | A question that clarifies | A question on a finding |
|---|---|---|
| What it is | what the user wants: purpose, input, output, steps, limits | something you found or prepared yourself: an audit finding, a fix with a trade-off |
| Options | the options you found, without a recommendation, and always the option "make me a proposal"; no real options found → an open question | the options, and your recommendation with its reason |
| When | one at a time, as the work reaches it, each after the one it depends on | collected until the work that raises them ends, then asked one after another; open with how many there are and one line on each |

A clarifying question has no recommendation because the
user's own reasons are what the skill is built on: offered a
recommendation, the user takes it and the reasons stay
unsaid. Chosen "make me a proposal" → propose one, with its
reasons, pros and cons, in the text, and let the user decide;
"take the proposal" alone is no proposal. Found no real
options → ask an open question, such as "What is the skill
for?": an option made up to fill a choice steers the user as
a recommendation does. A finding comes from your own work:
the user can only judge it if you say what you would do and
why.

## Each question

- Ask in plain text, not with a question tool that shows a
  dialog, unless the skill's own instructions name the tool: a
  dialog shows only a few lines, and one cut off a review's
  result, so the user saw neither the result nor what the
  question asked about. End each question with how to answer:
  "Answer A or B, or describe your case."
- One question means one thing to decide, asked once: no
  second question in the same message, not even as a
  follow-up ("And why …?") or as the same question in other
  words. The user answers the last one and the others get
  lost.
- It gives, in this order:
  1. what is to decide, why it comes up, and what the answer
     changes in what follows: the next steps, and the files
     or skills that change with it. The question carries what
     the user needs to answer it — on a resume the state of the
     work, at an acceptance the result — in the same message;
  2. one concrete example from the user's own project — a
     file, a run, a value they know — and what each option
     makes of it, before and after;
  3. what each option means for the user, and, for a
     finding, your recommendation with its reason.
- Where something exists already, keeping it as it is is one
  of the options: only next to it does the user see what a
  change gains.
- Measure every option by the same criteria, and give each
  option what the user loses with it, not only what they
  gain. An option without a cost was not checked.
- Mark what you assume and did not check as an assumption,
  apart from the facts: the user can then correct it before
  it decides the answer.
- Say whether the choice is easy to change later, or hard:
  after a commit, once a skill ships, once other skills read
  the file. It tells the user how long to weigh it.
- A question that is clear without an example — a yes or no
  on a step the user knows — stays short and needs none of
  this.
- When an answer raises a new question, add it and say why
  it came up.

## Wording

- Simplify, but keep the difference between the options:
  the user decides on it.
- Use the user's and the project's terms, not labels you or
  a report coined; explain a term you cannot avoid at once.
- Write in the register of ASD-STE100 Simplified Technical
  English, in whatever language you write: short sentences,
  one statement each, common words.
- Open with the point, then the detail.
