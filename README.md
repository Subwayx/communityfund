# CommunityFund

A community crowdfunding web application for CSC309 Project 2. It uses Python's standard library, SQLite, and server-rendered HTML and CSS.

## Run locally

Install Python 3.10 or later. Extract the ZIP, open a terminal in the extracted CommunityFund folder, and run:

```sh
python3 app.py --demo
```

Open http://127.0.0.1:8000 in your browser. If port 8000 is busy, run `python3 app.py --demo --port 8001` and open http://127.0.0.1:8001.

The app creates `communityfund.db` in the project directory. Data persists between launches. The demo seeds accounts and projects when the database has no users. To start a separate demo database, run `COMMUNITYFUND_DB=another-demo.db python3 app.py --demo`.

## Demo accounts

| Email | Role in the sample data |
|---|---|
| maya@example.test | Creator and funder |
| sam@example.test | Creator and funder |
| admin@example.test | Administrator |

All three demo accounts use the password `DemoPass123!`.

## Suggested walkthrough

1. Log in as Sam. Visit Campus Life to view community connections and post a message.
2. Open **A garden for everyone**. Record a $315 demo donation or try the $15 demo preorder and watch the progress bar. It starts at $185 of $500.
3. Leave a testimonial and rate Maya as an initiator through her profile. Maya can rate Sam as a funder.
4. Log in as Maya and mark the garden project complete once it reaches its goal. Preorders then show as ready for creator fulfillment.
5. Log in as the administrator and open **Admin** to view the funded-project count and average time to reach goals.
6. Register a new account to try profile editing and joining a community. Attempt to contribute before joining, then join and try again.

Payments are simulated in USD. The app never requests card details or charges money. Product preorders are recorded for creators, who arrange fulfillment after project completion. The demo accounts and server are intended for local coursework.
