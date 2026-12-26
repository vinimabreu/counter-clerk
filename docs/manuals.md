# The manuals

Four of the five machines have a manual here, 64 pages in all, written for this project. The fifth
has none on purpose. The agent may explain a machine only from that machine's manual.

- **An answer shows its page.** The pages go to Claude as search results with citations on. Under
  the answer, the panel names each page it cited and opens to the paragraphs. That text comes from
  the shop's own copy of the page, never from what the model sent back.
- **"The manual does not say" is an answer.** No manual for the machine, or an error code the manual
  does not list, comes back from the tool in those words. When pages do come back and none of them
  answers the question, it is the model that has to say so.
- **An error code is matched exactly.** A page that lists the code goes first, and the rest follow
  by meaning. Meaning alone usually finds that page too, but it always finds something. Only the
  exact match can tell that a manual does not list E7.
- **A page brings the ones it points to.** "Clean the hook as page 16 shows" comes with page 16.

The search model is bge-small-en-v1.5, running on the CPU next to the tools, so searching sends the
question to no other service. ONNX Runtime, which runs it, reports its own use to Microsoft by
default, and here that is off. The vectors of the pages are kept in the repository with a hash of
each page's text, and the migration refuses a page that changed without them.

`scripts/measure_search.py` asks 40 questions that have an answer, written before the search was:

| Order | Right page first | In the first 3 | In the first 4 |
|---|---|---|---|
| by words (Postgres full text) | 25 | 34 | 35 |
| by meaning | **33** | **37** | **39** |
| both, joined by rank | 31 | 36 | 36 |

Joining the two is common advice, and here it was worse, so it is not in the code. Four pages are
sent because of this table, which makes 39 of 40 a description of these questions and not a
forecast. The miss is "can I sew without it trimming the fabric?", with its page in seventh place.
There is no "too far away" cut either: the closest page is 0.18 to 0.48 away when there is an answer
and 0.37 to 0.56 when there is none, and no line drawn there separates the two.

The questions and the manuals have the same author, which is easier than real life. And manuals this
short, about 4,100 words together, would also fit in the prompt. The search is here for the shop
whose manuals do not.
