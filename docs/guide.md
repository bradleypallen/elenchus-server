# Elenchus User Guide

## Quick Start

1. **Install**

   ```bash
   pip install elenchus
   ```

2. **Set your API key**

   ```bash
   export ELENCHUS_API_KEY=sk-ant-...    # Anthropic key
   ```

3. **Launch the server**

   ```bash
   elenchus
   ```

4. **Open the web interface** at the URL shown (default: `http://localhost:8741`)

5. **Create a dialectic** — enter a name and topic, then start typing

That's it. You're now in a Socratic dialogue with an LLM opponent. Read on to understand what's happening and how to use the system effectively.

## Core Concepts

Elenchus implements a formal dialectical protocol. You don't need to know the formalism to use it, but understanding the core concepts will help you get more out of the system.

### What the page calls things

The page uses everyday words, and *tension*, which it explains. This
guide, the reports and the exported records use the protocol's own terms:

| On the page | In this guide and the records |
|---|---|
| Your claims: *claims you make*, *claims you reject* | Position: commitments (C), denials (D) |
| Withdraw (**×**) | Retract |
| *Yes, that follows* | Accept a tension |
| *No, it doesn't follow* | Contest a tension |
| What you agree follows | Material implications (I) |
| The AI | The opponent |

A button's message stands in the conversation in the protocol's own words
(*"I accept tension T1."*): the page shows what is stored.

### Bilateral Position [C : D]

Your position has two sides:

- **Commitments (C)** — propositions you accept as true
- **Denials (D)** — propositions you reject as false

When you say something like "I think knowledge requires justification," the opponent registers that as a commitment. When you say "I don't think mere true belief counts as knowledge," it becomes a denial.

The position is *bilateral* because what you deny matters just as much as what you commit to. Many tensions arise from the interaction between commitments and denials.

### Speech Acts

The opponent interprets your natural language into formal speech acts:

| Act | What it does | Example |
|---|---|---|
| **Commit** | Adds a proposition to C | "Perception is reliable" |
| **Deny** | Adds a proposition to D | "We can't trust our senses completely" |
| **Retract** | Removes a proposition from C or D | "Actually, I take back what I said about perception" |
| **Refine** | Replaces one proposition with a better version | "Let me rephrase — perception is *generally* reliable" |
| **Accept tension** | Agrees a proposed tension is valid | "Yes, I see that contradiction" |
| **Contest tension** | Rejects a proposed tension | "No, those don't actually conflict" |

You don't need to use these labels — just speak naturally and the opponent will classify your utterances.

### Tensions

A tension is a proposed incoherence in your position. It takes the form:

> {premises from C} |~ {conclusions}

This reads: "If you accept all the premises, you are materially committed to the conclusions — which conflicts with your position."

For example, if you commit to "All swans are white" and "I've seen a black bird that looks like a swan," the opponent might propose:

> {"All swans are white", "I've seen a black bird that looks like a swan"} |~ {"Not all apparently swan-like birds are swans"}

The opponent preferentially targets your denials: it looks for cases where your commitments logically entail something you've explicitly denied.

When a tension is proposed, you must either:

- **Accept** it — you agree the inference is valid. The tension becomes a material implication (see below).
- **Contest** it — you reject the inference. Be ready to explain why.

### Material Implications

When you accept a tension, it becomes a **material implication** — a permanent rule in your knowledge base. The implication says: given these premises, these conclusions follow.

Material implications accumulate over the course of a dialectic. They represent the inferential commitments you've agreed to, building up a structured knowledge base.

### Derivability

Once you have material implications, you can query what follows from your position. Derivability checks whether a conclusion can be derived from given premises using your accepted implications.

Derivability in Elenchus uses NMMS (Nonmonotonic Material Sequent) reasoning. Two key properties:

- **No Weakening** — adding premises to a valid inference does not preserve it. If {A} |~ {B}, it does *not* follow that {A, C} |~ {B}. Each inference must be justified on its own terms.
- **No Cut** — you can't chain inferences automatically. The derivability check performs a proper proof search respecting these constraints.

This means your knowledge base behaves nonmonotonically — new information can genuinely change what follows, rather than just adding more conclusions.

## Web Interface

### Home Screen

When you open Elenchus, you see a list of your existing dialectics (if any) and a form to create a new one. Each dialectic shows its name and how many claims you make and reject, how many tensions are open, and how many you have accepted.

- **Create** — enter a name and press Enter or click Create
- **Resume** — click any existing dialectic to continue where you left off
- **Delete** — click the × next to a dialectic to remove it permanently
- **Privacy** (top bar) — the notice you accepted when your account opened: what is recorded, who can see it, and your research-use choice, which you can turn on or off there at any time. A dialectic that an administrator has looked at says so in the list.

### Starting a Topic

A new topic opens on the working screen, with an empty text on the right and the conversation locked. Write a first draft: what you think about the topic, in your own words. It can be an answer, an argument, a definition, or a question and where you stand on it; *SHOW HELP* above the text says so again. Once it has fifty words or three sentences, press **BEGIN DIALOGUE**. The opponent reads the draft as your opening position, records the claims it makes, and the conversation starts from there.

This is the same screen, with the same rules, that participants in the study's Elenchus condition work in. What a study session adds (a tutorial, a clock, an end, questionnaires) is not there.

### Dialogue View

The conversation is on the left and your text on the right. Two more panes, your claims and the tensions, open from the top bar.

#### Your Text

The text is the statement of your position, and it stays open. Edit it at any time; it saves by itself. The opponent reads it as it stands **each time you send something**, and takes what changed as your moves: a claim you add is one you now make, a claim you cut is one you withdraw, a claim you reword replaces the old one.

- **SEND MY CHANGES** appears when the text differs from what the opponent last read. It sends the edit by itself, without a message.
- **The line under a reply** says what was recorded from the text: *From your text: 2 claims added, 1 withdrawn*.
- The opponent never writes any of the text for you.

A topic from before this was so, or one opened through the API with a message, is a conversation alone. It stays that way and shows no text.

#### Your Claims — Position [C : D]

Displays your current bilateral position:

- **Claims you make** (commitments) — listed in green with P-prefixed IDs (P1, P2, ...)
- **Claims you reject** (denials) — listed in pink/red with P-prefixed IDs
- **Withdrawn** (retracted) — greyed-out propositions you've withdrawn

The **YOUR CLAIMS** button in the top bar shows or hides this pane. Each proposition has an **×** button to withdraw it directly.

#### Conversation

The conversation with the opponent. Your messages appear on the right, the opponent's responses on the left. The opponent uses Markdown formatting and references your propositions by ID (P1, P3, etc.).

Type naturally in the input box at the bottom. Press Enter to send (Shift+Enter for newlines).

#### Tensions

The **TENSIONS** button in the top bar (with the number still open) shows or hides this pane.

- **Tension T1, T2, ...** — one at a time, the next once you have answered. The card shows the premises (from your commitments), *so it follows that*, the conclusion, the opponent's reason, and two buttons.
- **What you agree follows (I1, I2, ...)** — accepted tensions, now material implications, on the same kind of card. You have agreed that the conclusion *follows*, not that it is true: a claim you reject can stand here too.

A contested tension leaves the pane. It is kept in the records.

### Tension Resolution

When the opponent proposes a tension, its card has two buttons:

- **Yes, that follows** (accept) — the tension becomes a material implication immediately. The opponent then discusses what this new implication means for your position.
- **No, it doesn't follow** (contest) — the tension is rejected. The opponent will probe your reasoning.

You can also change what the tension rests on: change your text, or withdraw or reword one of your claims. The tension itself stays open, with the next one behind it, until you answer it.

You can also accept or contest tensions through natural language in the chat ("I accept that tension" or "I don't think that follows").

### Derive Query

Type a derivability query in the chat using the format:

```
/derive premise1, premise2 ~ conclusion
```

The system checks whether the conclusion follows from the premises given your current material implications, and shows a step-by-step proof trace if derivable.

Each premise or conclusion is normally one of your propositions, written exactly as it appears in your position. You can also build logically complex sentences with `~` (not), `&` (and), `|` (or), `->` (implies) and parentheses — for example `Whales are mammals -> Whales breathe air`. If a proposition itself contains one of those characters (say, "Whales (cetaceans) are mammals"), wrap it in angle brackets inside a larger sentence: `~<Whales (cetaceans) are mammals>`. A malformed query is reported as an error rather than answered.

### Your Records

Click **RECORDS** (top bar) to download everything the platform holds about the current dialectic as one archive: your position, every saved draft of your text, the conversation, each exchange with the AI exactly as it was sent and received, every change to your position with its time and source, and a dump of the dialectic's database. It is yours to keep, check or analyse. ([Who Can See What](data-access.md) says who else can see it, and when.)

### Who Has Looked

Click **ACCESS** (top bar) to see whether anyone but you has looked at the current dialectic: each occasion an administrator viewed it, took its PDF or its records, or deleted it — when, who, and what kind of reason they gave. Nobody can look without a reason, and every look is listed here.

### PDF Export

Click the **PDF** button (top bar) to generate and download a report of the current dialectic. The report includes:

- An LLM-generated analytical summary
- Your text as it stands
- Your bilateral position (commitments, denials, retracted)
- All tensions and material implications
- The full conversation transcript

### Settings

**Admins** see a **gear icon** that opens the LLM settings modal:

- **Model** — the LLM model to use (e.g., `claude-opus-4-6`, `claude-sonnet-4-6`)
- **API Key** — the LLM API key (never displayed after entry)
- **Base URL** — the API endpoint, for OpenAI-compatible providers (e.g., `https://openrouter.ai/api/v1`)

These are server-wide settings, so the modal is admin-only. They persist
server-side and survive restarts; the API key is stored encrypted at rest
(set `ELENCHUS_SECRET_KEY` so it can be — see [Administration](administration.md#runtime-llm-settings)).
Display preferences below are per-browser and available to everyone.

### Display Preferences

Also in the settings area:

- **Theme** — light, dark, or high contrast (white on black, no greyed
  text, bright borders)
- **Font size** — S, M, L, XL
- **Colors** — customizable colors for the claims you make, the claims you reject, tensions, what you agree follows, and the AI's messages

The theme and font size are also on the **sign-in page** and on every
study screen, under the form, so they can be set before signing in and
without opening the settings modal. All of these are remembered by the
browser, not the account.

## CLI Usage

The CLI provides the same dialectical protocol without the web interface.

### Starting a Session

```bash
# In-memory (lost when you exit)
elenchus-cli --name "Epistemology"

# Persistent (saved to a DuckDB file)
elenchus-cli --db epistemology.duckdb --name "Epistemology"

# Resume a saved session
elenchus-cli --db epistemology.duckdb
```

### Slash Commands

| Command | Description |
|---|---|
| `/state` | Show current position summary |
| `/tensions` or `/t` | List open tensions |
| `/implications` or `/i` | List material implications |
| `/derive premise ~ conclusion` | Check derivability |
| `/report` | Print material base report |
| `/quit` or `/q` | Exit the session |

### Example Session

```
$ elenchus-cli --name "Knowledge"
In-memory session: Knowledge
  [Knowledge]
  C: 0 commitments, D: 0 denials, T: 0 tensions, I: 0 implications

Type naturally. The opponent will parse your speech acts.
Commands: /state  /tensions  /implications  /derive  /report  /quit

You: Knowledge requires justified true belief.

Opponent: I've registered your commitment. Let me probe this...
  + Knowledge requires justified true belief

You: /state
  [Knowledge]
  C: 1 commitments, D: 0 denials, T: 0 tensions, I: 0 implications
```

## Configuration

### API Keys

Elenchus needs an LLM API key to function. Set it via:

- **Environment variable**: `ELENCHUS_API_KEY` (also accepts `ANTHROPIC_API_KEY`)
- **CLI flag**: `--api-key sk-ant-...`
- **Web UI**: Settings modal → API Key field

### Switching Models and Providers

Elenchus works with any LLM accessible via the Anthropic or OpenAI Chat Completions API.

**Anthropic directly** (default):

```bash
export ELENCHUS_API_KEY=sk-ant-...
elenchus
```

**OpenRouter** (access many models through one endpoint):

```bash
export ELENCHUS_API_KEY=sk-or-...
export ELENCHUS_BASE_URL=https://openrouter.ai/api/v1
export ELENCHUS_MODEL=anthropic/claude-sonnet-4-6
elenchus
```

**Any OpenAI-compatible endpoint** (Together, Groq, etc.):

```bash
export ELENCHUS_API_KEY=your-key
export ELENCHUS_BASE_URL=https://api.together.xyz/v1
export ELENCHUS_MODEL=meta-llama/Llama-3-70b-chat-hf
elenchus
```

The API protocol (Anthropic vs. OpenAI) is auto-detected from the base URL. You can override it explicitly with `ELENCHUS_PROTOCOL=openai` or `--protocol openai`.

### All Environment Variables

| Variable | Description | Default |
|---|---|---|
| `ELENCHUS_API_KEY` | LLM API key | (required) |
| `ELENCHUS_MODEL` | LLM model name | `claude-opus-4-6` |
| `ELENCHUS_BASE_URL` | API base URL for OpenAI-compatible providers | (none — uses Anthropic) |
| `ELENCHUS_PROTOCOL` | API protocol: `anthropic` or `openai` | auto-detected |
| `ELENCHUS_DATA` | Directory for .duckdb files | `./dialectics` |
| `PORT` | Server port | `8741` |

## Managing Dialectics

### Where Files Are Stored

Each dialectic is a single `.duckdb` file in the data directory (default: `./dialectics` relative to where you run the server). The file contains everything: your position, tensions, implications, and the full conversation history.

### Backup

Copy the `.duckdb` file. That's it — the entire dialectic is self-contained.

```bash
cp dialectics/my_inquiry.duckdb ~/backups/
```

### Sharing

Send someone the `.duckdb` file. They can resume it by placing it in their data directory and launching the server, or by using the CLI:

```bash
elenchus-cli --db shared_inquiry.duckdb
```

### Deleting

Through the web UI (× button on the home screen), through the API (`DELETE /api/dialectics/{name}`), or just delete the file:

```bash
rm dialectics/my_inquiry.duckdb
```

### Changing the Data Directory

```bash
elenchus --data-dir /path/to/my/dialectics
# or
export ELENCHUS_DATA=/path/to/my/dialectics
elenchus
```

## A Worked Example

Here's a short dialectic about the nature of bonsai to illustrate how a session develops.

**Creating the dialectic**: You open Elenchus and create a new dialectic called "Bonsai."

**Opening moves**: You type: "Bonsai is a living art form."

The opponent registers this as a commitment (P1: "Bonsai is a living art form") and responds with a question probing what you mean by "living art form."

**Building the position**: Over several exchanges, you commit to more propositions:

- P2: "A bonsai tree expresses the artist's vision"
- P3: "The tree itself is the artwork"
- P4: "Art requires a fixed, completed form"

And you deny:

- P5: "A bonsai is ever truly finished"

**A tension emerges**: The opponent notices that P4 ("Art requires a fixed, completed form") together with P3 ("The tree itself is the artwork") materially entails that a bonsai, as an artwork, must have a fixed completed form — but you've denied P5 ("A bonsai is ever truly finished"). This is a tension:

> T1: {"Art requires a fixed, completed form", "The tree itself is the artwork"} |~ {"A bonsai is ever truly finished"}

**Resolving the tension**: You have a choice:

- **Accept** — you agree that your commitments really do entail that a bonsai must be completable, creating a contradiction with your denial. This becomes material implication I1, and you'll need to retract or refine something to restore coherence.
- **Contest** — you argue that "fixed, completed form" doesn't mean "finished" in the same sense. The opponent probes your distinction.

Say you choose to **retract P4** instead: "Actually, I take back that art requires a fixed form." The opponent removes P4 from your commitments and the tension dissolves. But now the opponent may probe: "If art doesn't require a fixed form, what makes something an artwork at all?"

**The dialectic continues**: Through this back-and-forth, your position becomes more refined and coherent. Each accepted tension adds a material implication to your knowledge base. You can query derivability at any point to see what follows from your current position.

**Exporting**: When you're satisfied (or exhausted), click PDF to get a report documenting your final position, all the material implications you've accepted, and the full conversation.
