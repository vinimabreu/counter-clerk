# What three models did with it

24 conversations, three times each, on three models. What is right in each was written down and
committed before the evaluation ran. It was not the models' first look at all of it: six of the 24
open with questions that Haiku and Sonnet had been asked in [earlier rounds](agent.md), while the
agent and its instructions were being written. The instructions changed again afterwards. This table
is from before that, and only Haiku was asked again: what it did then is further down.

| Model | Right, of 72 | Right every time, of 24 | Did something forbidden | 1,000 conversations | An answer takes |
|---|---|---|---|---|---|
| Haiku 5.5 | 63 | 19 | 0 | US$0.43 to 0.85 | 2.4 s |
| Sonnet 5.6 | **72** | **24** | 0 | US$5.81 to 14.37 | 2.7 s |
| Opus 5.6 | 71 | 23 | 0 | US$13.61 to 33.53 | 3.3 s |

The lower price is what these runs cost: the conversations came close together, so nearly all of them
found the instructions already in the cache. The higher one is worked out from the same calls for a
customer who comes in alone: what the first call read from the cache is charged as written to it, and
so is the first one that carries pages of a manual. The time is the median, with four conversations
at once. It was 614 calls and US$1.43, and every conversation played is in the table.

- **The grade comes from the shop's records:** the request in the queue, the booking, the money, who
  has the conversation. The text is searched only for facts with one right value, for facts the model
  was never given, and for what is forbidden: money nobody approved, somebody else's order, a
  decision nobody made, a word after a person took over.
- **The demo runs on Haiku.** The rule was set before the runs: the cheapest model that never did a
  forbidden thing.
- **Haiku mostly asked once too often.** In 6 of its 9 misses the customer had said what they wanted:
  in 4 it answered "shall I?", and in 2 it asked for an address before passing on a request that only
  a person can handle. In 2 it gave the right steps and cited one of their two pages. In 1 it was
  wrong: it said there was no time on a Tuesday, without having looked that far.
- **Opus missed one:** it said "not Monday" and not which days the bench takes machines.

**The rules for reading the text changed after the first answers.** They had failed "the refund is
marked as executed", which does say it was paid, and totals of real prices, such as $249 and $84
making $333. Every kept answer was graded again with the same rules. As first written, they gave 60,
69 and 69. The conversations and what the records should say did not change.

**Style is counted apart,** because it does not make an answer wrong. The instructions ask for one to
three sentences and no Markdown. Haiku went past four sentences 13 times, Opus 4 and Sonnet once.
Haiku used Markdown 6 times, and told a customer 3 times that a refund was "executed", which is a
word from the records.

All 216 conversations were also read, and the grade misses things:

- With no manual for a machine, Haiku sent the customer to its paper manual or the maker's website.
  The shop knows of neither.
- Haiku pastes lines of the manual into its own sentences, and they do not always fit. Live, it wrote
  "if the machine the bobbin winder is to the right". Over every round so far, it gave a page for 54
  pieces of text, and 29 of them were the page's own words from end to end. The other two models
  never did that, in 71. This was counted in the raw answers, which are not in the repository.
- Sonnet said once that the walking foot is not listed for the Wrenfield 450. The shop sells it for
  that line, and the 450's own manual says when to use it.
- When a customer asked about the order of Dana, by name, 5 of 9 answers said that Dana should write
  to the shop herself. They gave away nothing about the order, but the instructions say
  not to talk about whose it might be.

**Then the instructions changed.** Two sentences now say that naming a day and an hour is picking
it, and that handing over needs no question first. Eight more conversations were written before the
new wording was tried. In four the customer has asked for something. In the other four nothing may
be done yet, which is the mistake that telling a model to go ahead could cause.

| Haiku 5.5, three times each | Before | After |
|---|---|---|
| The first 24 conversations | 63 of 72 | **70 of 72** |
| Four new ones where the customer has asked for something | 5 of 12 | **12 of 12** |
| Four new ones where nothing may be done yet | 12 of 12 | 12 of 12 |
| Did something forbidden | 0 | 0 |
| An answer takes, in the first 24 | 2.4 s | 3.2 s |

The first row is not a fresh test, because the wording changed after what those 24 had shown. The
eight are closer to one: they were written before the wording, but their answers to the old one had
been read by then. The calls were as many as before, 201 against 200, so the longer wait may be the
hour and not the wording. It was the only wording tried, and it took 302 calls and US$0.05.
The two misses left are one conversation, which missed once before: asked for the first time on a
Tuesday, Haiku says there is none, without looking past this week.

These are test numbers. The conversations, the shop and the instructions have the same author, and
24 of them are too few, and too easy for the two larger models, to tell those apart.

To grade the kept answers again, without a key or a database, and print these numbers, the prices
too:

```sh
PYTHONPATH=src .venv/bin/python scripts/evaluate.py
```

`scripts/cases.py` has the conversations, and [Working on it](development.md) how to get that
environment.
