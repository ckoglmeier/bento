# bento

A tidy little box for what's next.

![The Bento Inbox: blocked work, plans to approve, and finished work to accept, in one queue](website/board.png)

## Why this exists

Bento is the AI harness for people who think like a PM. That's how I work. I'm the product person, and Claude Code and Codex are my builders and testers across several products at once. The tools for keeping that work straight didn't fit, so I built this.

- **Trackers are too much.** Linear is too much for one person and a few agents. That setup needs a queue everyone can read, not a system to administer.
- **Agents don't share a queue.** A Claude session can't see what a Codex session picked up. I was the one keeping the order in my head.
- **Handoffs have no home.** A common one: I iterate in Codex, then hand a set of epics to Claude with an implementation doc. That handoff shouldn't depend on me copying text between windows.
- **Checking on agents is a chore.** Work finishes while I'm elsewhere, and nobody tells the session that was waiting. A session should hear back when the work is done, without polling.
- **Product docs drift.** Backlogs and release plans live in each repo, with a copy in every worktree and branch. One of my backlogs still listed shipped work as unmerged.
- **My own tracking was on paper.** Agents can't read a sticky note.
- **Release dates don't line up.** I often time writing to warm up an audience before a product release. Working backward takes apps and writing on one calendar, with dependencies you can see.

## What it is

Bento is a kanban board and product-doc home that you and your coding agents can all read and write. It's plain Markdown on your own machine, with one small script and a web board. The board needs Python 3.9+ and Git. Optional agent features use your installed tools and their accounts.

- **One view across projects**, filterable down to one.
- **Epics, not tickets.** Each card is a meaningful group of work with a clear "done when".
- **Implementation, testing, release, and writing plans**, pulled from your backlogs and roadmaps.
- **Agent handoffs.** Iterate with one agent, then hand epics and a plan to another.
- **Capacity routing.** See who has subscription capacity to build and who can independently review. Assignment alone starts no session.
- **Local implementation runs.** Start from either chat. Opt in by checkout to get a tested Git candidate in Review. You can separately allow matching approvals to write the selected files locally.
- **Independent cross-review.** Ask the other agent to check a specific build and return findings on the same card. Run `kb cross-review --help`. This optional step uses the installed model CLI and shares the selected input with its provider. Read [the handoff rules](AGENTS.md#independent-cross-review) before using it. Review sessions exit when finished. Local acceptance never pushes a branch or publishes a release.
- **Safe claiming**, so two agents can't take the same card.
- **Inbox:** one ranked queue of everything waiting on you, cleared from the keyboard. You pick the sections and their order.
- **Delivery view:** what to take up next, what each item still needs from you, and what is ready to verify.
- **Calendar view:** milestones across projects, and how the work feeding each one stands.
- **Edit docs your way:** write on the board itself, or start a Codex or Claude Code thread on any doc.
- **A reviewer agent** that accepts, sends back or flags finished work, so you only see what needs you. Use `kb rules` to see the current Review limit and `kb show MA12` to see why a card is waiting. After acceptance, open **Review history** on the Done card to read the original report.

## Requirements

- Python 3.9+ and git.
- Claude Code, Codex, or both.
- macOS. That's where Bento is built and tested. Linux is untested. Windows won't work, because Bento relies on Unix file locks.

## Setup

```bash
git clone https://github.com/ckoglmeier/bento.git ~/bento
mkdir -p ~/.local/bin
ln -s ~/bento/kb ~/.local/bin/kb
kb init ~/bento-data --owner yourname
kb install-agents
```

If your shell can't find `kb`, add that folder to your path and open a new terminal:

```bash
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc
```

The tool and your data stay separate. This repo holds only code. Your board, docs, and plans live in a workspace folder on your machine. While it runs, Bento snapshots that folder to its own local git repo about once a minute. It never pushes those snapshots anywhere.

`kb install-agents` adds a short marked section to `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`, and lets Codex's sandbox write to the workspace.

## First five minutes

1. Connect a project and open the board:

   ```bash
   kb connect ~/code/my-app --import-docs
   kb open
   ```

   Later, `kb open` or telling your agent "open bento" brings the board back up. Saying "note for bento" saves a summary of the discussion to Backlog as a note for you. "Review bento" has Claude sort what's waiting in Review.

2. In that project, ask Claude Code or Codex: "Read our backlog and add the next few epics to Bento." They land in Backlog.
3. On the board, drag the one you want first into Next.
4. Ask your agent "What's next?" It answers from the board and changes nothing. Tell it to pick the work up, and it claims the card and finishes into Review for you to check.

## Try a local run

Use a trusted project on macOS with system Python, Git, Claude Code and Codex signed in on subscriptions. Start in the connected Git root. The owner runs these commands in a separate interactive terminal. Check the path and type the requested mode to confirm. This prompt prevents accidental activation. It cannot protect against another process running as you.

```sh
kb route --on
kb route --runs review
kb route --status
```

The first command turns on assignment. The second lets Bento share the selected files and goal with both providers and run Python unittest checks on this Mac. The third shows local settings without querying accounts. If Claude needs a folder decision, inspect your Bento checkout before opening Claude Code there. Bento never answers that prompt.

Ask either agent to implement a small change. It prepares the files and tests and stays for the result. To run a queued card explicitly, use `kb run MA12 --as codex --edit app.py --test tests/test_app.py`. For direct Backlog work include `--asked` with the request. Keep secrets and customer data out of file selections, titles and goals.

**Review mode keeps your checkout untouched.** Inspect the saved Git ref with `git show <ref>`. Accepting the card does not copy files. For automatic local edits, the owner can choose `kb route --runs apply`. In apply mode, Bento moves an eligible run to Done when the builder and independent reviewer approve the same tested version. Enabling it leaves cards already in Review unchanged. Existing holds, child safety and legal questions require the owner. No run pushes, merges, deploys or publishes.

Use `kb route --runs off` to revoke permission for this checkout. Turning off assignment with `kb route --off` invalidates existing run permissions. If a terminal dies mid-run, `kb run MA12 --as codex --recover` moves interrupted work to owner Review without starting over. It refuses an active run.

Bento keeps candidate snapshots in local Git under `refs/bento/runs/` until you remove them. A stopped run can leave a snapshot even when your working files were restored. Check the card or list snapshots with `git for-each-ref refs/bento/runs/`. Use explicit branch and tag pushes. A mirror push would also publish these snapshots.

Only select trusted code. The test environment restricts network, writes and processes. The tests and generated code still share a Python interpreter. Malicious code could still interfere with a test result. Package installs, browser checks, large changes and release tests belong in the manual workflow.

## Keep projects small

Give both agents the same checkout and one short set of instructions. Keep the board and product docs in a separate workspace. Use a second worktree only for overlapping edits. [Folder layout and chat cleanup](https://buildwithbento.com/docs#project-folders) covers what to share and what to keep local.

## Update or remove

```bash
cd ~/bento && git pull --ff-only
kb --version
```

Bento 1.2 reads your existing workspace. Updating never enables project runs. Restart the macOS service when idle, refresh the board and run `kb install-agents` again to refresh the managed instructions. Keep the full checkout, including `bento_attempts.py`, alongside `kb`.

`kb uninstall-agents` removes what `kb install-agents` added and leaves your workspace alone. `kb service uninstall` stops the background service if you turned it on.

## Docs

The [docs](https://buildwithbento.com/docs) cover how the board works, plans, handoffs, hearing back without polling, milestones, recurring reports, and every command. The rules agents follow are in [AGENTS.md](AGENTS.md), and `kb rules` prints them.

## Support

I built this for my own work. Issues are welcome, and support is best effort.

## License

[MIT](LICENSE)
