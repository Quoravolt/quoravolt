# The shared bot's server

Only the owner of a shared Quoravolt bot runs this. It holds the bot's token and carries answers between Telegram and each user's computer.

## On Render

[render.yaml](../render.yaml) has all the settings. It uses the free plan:

- The server sleeps after 15 minutes without requests. The next approval request wakes it, which takes about a minute. Quoravolt waits for that.
- While it sleeps, the bot does not answer. Telegram keeps messages, including `/stop`, for up to a day, and the server acts on them when it wakes.
- Its files are lost whenever it sleeps. That is safe: see "What is kept where" below.
- Render may restart it at any time. A request that was waiting then expires, and its action does not run.

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy its token. Nothing else may use this bot.
2. In the [Render dashboard](https://dashboard.render.com), choose **New > Blueprint** and connect this repository.
3. Paste the token when Render asks for `QUORAVOLT_BOT_TOKEN`, check that the plan is free, and create it.
4. When it is live, open `https://YOUR-SERVICE.onrender.com/health`. It should say `{"ok": true}`.
5. Check that it sees real addresses, or everyone will share one connection limit:

   ```bash
   curl https://YOUR-SERVICE.onrender.com/address
   curl -H "X-Forwarded-For: 6.6.6.6" https://YOUR-SERVICE.onrender.com/address
   ```

   In both, `address` should be your own public address. If not, find yours in `chain`, count its place from the end, and put that number after `--proxies` in `render.yaml`.
6. Try it: `quoravolt init --relay https://YOUR-SERVICE.onrender.com`

To make it the default for everyone, set `SHARED_RELAY` in `src/quoravolt/relay.py`.

While a new version replaces the old one, approvals may fail for a minute or two. Actions waiting then do not run.

## What is kept where

- **Each user's computer** holds its token and a signed pass saying which Telegram account approves for it.
- **Telegram** holds the time each person last sent `/stop`, in that command's description in their chat. Passes from before then stop working.
- **The server's file** holds only working notes.

Passes are signed with a key made from the bot's token. If you replace the token, everyone has to run `quoravolt init` again. That is also how to disconnect everyone in an emergency.

## Somewhere else

```bash
pip install .
python relay/relay_server.py --host 0.0.0.0 --proxies 1
```

- Set `QUORAVOLT_BOT_TOKEN` using the host's secret settings. The port comes from `--port`, or else the `PORT` setting, or else 8080.
- Put HTTPS in front. The program itself speaks plain HTTP. `--proxies` is how many trusted proxies add to `X-Forwarded-For`; leave it out if there are none.
- Run exactly one copy. Two would compete for the bot's messages.

`GET /health` answers 200 while Telegram can be reached, and 503 after two minutes without it.
