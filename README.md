# Personal finance dashboard and daily money check

A small program that keeps your bank and card transactions in one file on your own computer and shows them as a dashboard. It also answers one question every day: **do I need to do anything about my money today?**

That daily check is a plain-text briefing. You can read it yourself, have a scheduled job write it to a file, or have any AI coding agent read it and tell you the answer in a few sentences.

Everything stays in this folder. Nothing is uploaded. The one outside connection is optional bank sync through SimpleFIN, which can read your accounts and cannot move money.

## What you get

A dashboard in your web browser with six pages and a Settings button.

- **Today**
  - *Available to spend*: what is left in your bank accounts after everything scheduled comes out before your next paycheck, and what that is per day. The next two pay periods are underneath.
  - *Everyday spending*: what usually leaves your bank accounts without a schedule (debit card, cash, payment apps), the last two weeks against the two before, and a bar for each week.
  - *Your bank accounts*: each balance, then every card payment, rent and bill scheduled to come out of it, in date order, with what each one leaves. An account that would go below zero says so, with the date.
  - *To do*: the most urgent things, each one sentence with a button that opens the right website, plus Done and Later. Steps to lower your interest and to cut subscriptions are grouped underneath.
- **Calendar**: the next 7 days, your projected bank balance day by day for about two months, and a month view. Days where an account would go below zero are outlined.
- **Budget**: each pay period in full, with a box to try a daily spending limit. Monthly limits you set for each spending category, and what is left this month. Your income sorted the Cashflow Quadrant way: E (employee), S (self-employed), B (business owner), I (investor).
- **Money health**: how much you spend against what comes in, each card with its rate and payoff time, interest by month, a what-if calculator for consolidating debt, and fees and habits that add up.
- **Subscriptions**: every recurring charge it finds, as cards or as a table: what it costs and how often, which account pays, when it charges next, and how to cancel it. You mark each one Keep or Cancel.
- **Spending**: by month, category, merchant and account, with a searchable list of transactions where you can fix a category.
- **Settings**: the bank connection, your balances, and where your data lives.

From the command line you also get:

| Command | What it does |
|---|---|
| `python3 fin.py serve` | runs the dashboard; open http://127.0.0.1:8765 in your browser |
| `python3 fin.py connect` | connects your banks through SimpleFIN (asks for a setup token) |
| `python3 fin.py sync` | pulls new transactions and balances from SimpleFIN |
| `python3 fin.py brief` | prints today's briefing |
| `python3 fin.py import` | loads CSV files from `inbox/` |
| `python3 fin.py recurring` | lists recurring charges in the terminal |
| `python3 fin.py cancel-guide` | writes every recurring charge and how to cancel it to `reports/` |
| `python3 fin.py counseling-prep` | writes a worksheet for a session with a nonprofit credit counselor to `reports/` |
| `python3 fin.py demo` | makes fake demo data |

The `reports/` folder is private, like your data. A to-do item gets an "Open" button for a file in it only while that file exists: the prep sheet that `counseling-prep` writes, and two optional notes of your own, `reports/call-scripts.md` and `reports/debt-consolidation-research.md`.

## What you need

- Python 3.10 or newer. Check with `python3 --version`.
- A web browser.
- Nothing to install. The program uses only what comes with Python.

The automated test workflow covers Windows, macOS and Linux. On Windows, use `py` (or `python`) wherever the examples say `python3`.

## A quick look with demo data

```
python3 fin.py demo
python3 fin.py serve --demo
```

Then open http://127.0.0.1:8765 in your browser. Press Ctrl+C in the terminal to stop it.

The demo is a made-up year of transactions. It shows the Subscriptions and Spending pages. Today, Calendar, Budget and Money health need your own accounts, balances and cards, so the demo leaves them out.

## Connect your banks with SimpleFIN

This is the easiest way to keep the dashboard current. [SimpleFIN Bridge](https://bridge.simplefin.org) is a separate service that costs **$1.50 a month or $15 a year**. You pay SimpleFIN, not this project.

How it keeps you safe:

- You link each bank on SimpleFIN's own website. This program never sees a bank username or password.
- The connection is **read-only**. This program asks SimpleFIN for balances and transactions. It has no way to move money, pay a bill or change anything at a bank.
- It only talks to `simplefin.org` addresses, over an encrypted connection.

Steps:

1. **List your accounts first.** Make your `config/` folder and put your own accounts in `config/accounts.json`. See [Set up config/](#set-up-config) below.
2. **Create a SimpleFIN account** at https://bridge.simplefin.org and link each of your banks there.
3. **Create a setup token.** In SimpleFIN, add a new app connection and copy the setup token it shows. A token works once.
4. **Paste the token into this program, and nowhere else.** Either:
   - start the dashboard (`python3 fin.py serve`), press **Settings**, and paste it under **Bank connection**, or
   - run `python3 fin.py connect` and paste it when asked (it stays hidden as you paste).

   **Never paste the token into a chat with an AI.** Do this step yourself.
5. **Match your accounts.** The Settings page lists every account SimpleFIN found. For each one, pick which account in your `config/accounts.json` it is, or pick "Don't import". The program suggests a match when the last four digits agree, or when the bank and the kind of account do. Check each one, then press **Save and sync**.

After that:

- Each time you open or reload the dashboard, it syncs by itself if the last sync is more than 6 hours old.
- **Sync now** on the Settings page and `python3 fin.py sync` pull on request. The program refuses to ask again within 30 minutes (10 minutes for the Sync now button) and stops at 12 requests a day. SimpleFIN expects 24 or fewer requests a day, and banks update about once a day anyway.
- The first sync brings in about 40 days of transactions. Yearly subscriptions and spending trends need more history than that, so it is worth importing CSV files for the past 12 months once (next section). Rows that are in both are counted once.

What a sync does:

- Adds transactions using the bank's account and transaction identifiers. CSV/feed overlap allows up to four days of posting-date drift and normalizes trailing confirmation/reference numbers. A shortened merchant name with date drift, or a source with no merchant identity, can match only one candidate of the same account and amount in that window. Different named merchants or recipients remain separate, and the match is remembered so a later charge cannot reuse it. Ambiguous matches are kept as separate rows for review rather than discarded.
- Updates bank balances in `config/balances.json`, and the balance of each card that is listed in `config/cards.json`.
- Shows any message SimpleFIN returns, such as a bank that needs you to sign in again on SimpleFIN's site.

What it does not do: SimpleFIN has no interest rates, credit limits, due dates or minimum payments. You copy those from each card's website into `config/cards.json`.

Only USD accounts are supported. Matching a non-USD account stops the sync with an explanation; choose **Don't import** for that account. Amounts are never silently converted to dollars.

Where the connection is stored: `data/simplefin_access`. On macOS and Linux the file is restricted to its owner (mode 0600). On Windows its contents are encrypted with the current Windows user's DPAPI keys; older plaintext connections are upgraded when loaded. Moving a Windows connection to another account or computer may require connecting again. **Treat that file like a password.** Never share it, print it or commit it. Your account matches are in `config/simplefin_map.json`.

To disconnect: Settings, **Manage accounts**, **Disconnect**, then **Yes, disconnect**. That deletes `data/simplefin_access` from this computer. To end access completely, also remove the app connection on SimpleFIN's website.

## Or import CSV files

You can use the dashboard without SimpleFIN, or use both.

1. On your bank's website, find **Download** or **Export** near the list of transactions and choose **CSV** (some banks call it "Comma Separated" or "Microsoft Excel"). Not PDF, QFX or OFX. The first time, go back 12 months if the site allows it.
2. Put each file in that account's folder inside `inbox/`. The folder name for each account is the `folder` value in `config/accounts.json`, for example `inbox/Checking/`.
3. Run:
   ```
   python3 fin.py import
   ```
4. Open the dashboard: `python3 fin.py serve`.

Importing again is safe. A file that was already imported is skipped, and so is any row that is already in the database.

The importer knows the CSV layouts of Capital One, Apple Card, Bank of America, Wells Fargo, PNC and Fidelity. Other CSVs need a date column, a description column and either one amount column or separate debit and credit columns. A recognized header with no activity imports successfully with zero rows. Fidelity's trailing single-cell disclosure paragraphs are accepted; malformed rows between transactions or populated invalid transaction rows reject the whole file with row numbers and reasons. Fix the export and import again. A rejected file is not marked already imported.

For a generic credit-card CSV with one amount column, the program can infer the sign only from consistently signed issuer repayment labels, including `Payment`, `AUTOMATIC PAYMENT - THANK YOU` and `PAYMENT*THANK YOU` with a location suffix. Merchant names containing "payment", refunds and mixed-sign repayments do not establish a convention. Otherwise set `"amount_sign": 1` on that account in `config/accounts.json` if purchases are negative, or `"amount_sign": -1` if purchases are positive. This avoids turning a refund-only export into purchases. The setting also works for generic bank exports with reversed signs. Recognized formats and separate debit/credit columns keep their defined conventions.

Correcting a bank-account match moves history with a recorded provider identity on the next sync, including older rows outside the fetch window. If a transaction also came from a CSV in the old account, that independent CSV row is retained. Existing mapping keys and fetched transactions are upgraded automatically when their provider identity is unambiguous; colliding legacy account IDs must be matched again. Rows imported by older versions outside the current bank fetch window have no recorded provider identity and cannot be reassigned automatically.

Balances now record which bank-feed account supplied them. After a remap, an old destination balance is cleared only when that identity positively matches; manual balances and balances from other feeds are preserved. Legacy balances without that evidence remain visible with a persistent warning to reconfirm them. A cleared card balance becomes unknown without removing its rate or payment settings. Provider corrections update transaction dates and amounts even when the transaction was also imported from a CSV, and remapping back rejoins an established CSV match.

With CSV files only, type your bank balances into `config/balances.json` and update them on the Settings page. Bank sync does this for you.

## Set up config/

Your settings live in a folder named `config/` that is yours alone and is never committed to git. Start from the examples:

```
cp -r config.example config
```

If a `config/` folder is already there (the program makes one when you connect bank sync), copy the example files into it instead. The `-n` leaves alone any file you already have:

```
cp -n config.example/*.json config/
```

Then open each file in `config/` in a text editor and replace the made-up entries with your own. Every file has a `_help` line at the top that explains its fields.

| File | What it holds | Needed? |
|---|---|---|
| `accounts.json` | your accounts: a short id for each, its bank, its type (bank, credit or brokerage), its `inbox/` folder and its last four digits | yes |
| `cards.json` | each credit card's rate, limit, balance, due date, minimum and autopay, copied from the card's website | if you have cards; otherwise use `"cards": []` |
| `balances.json` | what is in each bank account and the day you read it | yes, unless bank sync fills it in |
| `profile.json` | your first name, your yearly pay, accounts bank sync must skip | optional |
| `rules.json` | your own matching rules, for example to mark a payment to your landlord as Rent | optional |
| `subscriptions_seen.json` | subscriptions billed through your Amazon account, copied by hand | optional |
| `today.json` | your own wording or button for an item on the Today list | optional |

An uncovered card minimum is reserved from Available to spend, even after its due date. It is shown as **unconfirmed**, not proof of a missed payment. After checking the card's payment history, set `minimum_paid_for` on that card to its statement's `due_date` (for example, `"minimum_paid_for": "2026-12-10"`). This confirms only that statement and stops the overdue confirmation reminder; it does **not** release cash that is still leaving your bank.

After the payment clears the funding bank, record both the statement it clears and the clearing date or time. For example, these fields on the card confirm the December 10 statement, cleared December 11:

```json
"minimum_paid_for": "2026-12-10",
"minimum_payment_cleared_for": "2026-12-10",
"minimum_payment_cleared_at": "2026-12-11T14:30:00"
```

The reserve is released only when both statement dates match the current `due_date`, `pay_from` identifies the funding bank, and that account's balance snapshot is at or after the clearing timestamp. If either time value contains only a date, the balance must be from a later day. Without these confirmations and a sufficiently recent funding balance, the amount stays reserved from the combined bank total. Update the due date and minimum for the next statement; old confirmation and clearing fields do not confirm a new statement.

Forecasts use observed history rather than treating missing earlier months as zero spending. They flag short histories, but transaction dates cannot prove that an import is complete. Payroll projections require a recent repeating stream; an old employer or a single deposit is not projected indefinitely. Recognized twice-monthly payroll uses calendar dates, with 24 payments per year, rather than a two-week interval. Holiday shifts and changes in pay still need checking against your employer's schedule.

Recurring charges are tracked separately for each account. An old merchant-wide Keep or Cancel choice carries forward only if it matches one account's stream unambiguously; otherwise those streams return to Review so a cancellation on one account cannot hide a charge on another.

The first name is optional. With `"first_name": "Alex"` the dashboard says "Good morning, Alex." and "Alex, pay $40 more on your card". Without it, it says "Good morning." and "Pay $40 more on your card".

The program writes three more files in `config/` by itself: `budget.json` (your monthly limits), `income.json` (your income boxes) and `simplefin_map.json` (your bank-sync matches).

Do the editing before your first import or sync. If you already imported with the example accounts still in place, delete `data/finances.db` and import again.

## The daily check

```
python3 fin.py sync
python3 fin.py brief
```

`sync` pulls from your banks (skip it if you do not use bank sync). `brief` prints the briefing: how fresh the numbers are, each bank account and what is scheduled to come out of it, what is available to spend, your everyday spending, cards that are past due or over the limit, the to-do list, and what is new since the last check. Lines that start with `WARNING` or `SHORT` matter most.

`brief` only reads. It remembers the newest transaction it has shown, so the next briefing can say what is new. Add `--peek` for a second look that leaves that marker alone.

[docs/daily-check.md](docs/daily-check.md) shows three ways to run it every day.

## Using it with an AI agent

Any AI coding agent that can run commands in this folder can do the daily check for you and answer in a few sentences.

- [AGENTS.md](AGENTS.md) tells an agent how to run the check, how to read the briefing, how to answer and what it must never do. Most coding agents read that file on their own when started in this folder.
- [skills/money-check](skills/money-check/SKILL.md) is the same routine packaged as an agent skill. [skills/README.md](skills/README.md) says how to install it.

Two things to know before you do this:

- Whatever the agent reads, including the briefing with your balances, is sent to that agent's provider to be processed. Use an agent you trust with that.
- Connect your banks yourself. Never give an agent your SimpleFIN setup token, and never ask it to sign in to a bank.

## What this tool never does

- **It does not move money.** It cannot pay, transfer, cancel or change anything at a bank, a card company or a merchant. The buttons on the to-do list open the right website for you to do it yourself. Marking a transfer "I moved it" only records it here.
- **It does not sign in to your banks.** It never asks for, sees or stores a bank username or password.
- **It does not store passwords.** The only secret it keeps is the SimpleFIN connection in `data/simplefin_access`, which can read your accounts and nothing more.
- **It cannot be reached from other computers.** The dashboard answers only on this computer (127.0.0.1) and refuses requests addressed to any other name.

## Privacy

- Everything stays in this folder: the database in `data/`, your settings in `config/`, your CSV files in `inbox/`, and anything the program writes in `reports/`. Nothing is uploaded.
- The only internet requests the program makes are to SimpleFIN, and only after you connect bank sync.
- An AI agent is a separate thing. If you have one read your briefing or your files, that text goes to the agent's provider to be processed.
- `.gitignore` keeps your data out of git: `data/`, `config/`, `inbox/`, `statements/`, `reports/`, `demo/`, every `.db` and `.csv` file, and `dashboard/icons/` (logo files you add yourself).
- **Never commit `config/` or `data/`.** If you publish your own copy of this project, check `git status` first and make sure none of those folders is listed.
- CSV exports usually hold only the last four digits of a card number. Do not put passwords or full account numbers in this folder.
- To back up your data, copy `data/` and `config/` somewhere private.

## Running the tests

```
python3 -m unittest discover -s tests -v
```

The tests use made-up names and numbers and do not touch your data or any external service. HTTP tests run on an ephemeral loopback port. Windows tests exercise real user-scoped credential encryption; macOS and Linux tests verify owner-only file permissions. The original `python3 -m unittest tests.test_finlib` command also works.

For the optional dashboard browser tests, install Node.js and run `npm ci`, `npx playwright install chromium`, then `npm run test:browser`. These development dependencies are not needed to run the application. The browser tests start their own synthetic dashboard and check draft preservation, failed saves and error recovery.

## Not financial advice

This is a bookkeeping tool. It adds up your own numbers and shows what the arithmetic says. The thresholds it uses to flag things are common rules of thumb. Nothing in it is financial, legal or tax advice, and it does not know your whole situation. Decisions about your money are yours.
