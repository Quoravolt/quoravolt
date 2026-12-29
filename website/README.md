# Waitlist website

Plain HTML, CSS and JavaScript, with a small signup function. Made for Cloudflare Pages, whose free plan is enough to start.

- `details.json`: who runs the site. The legal pages use it, and the site will not build for publishing until it is complete.
- `pages/`, `layout.html`, `public/`: the site itself.
- `film/`: draws the short clips that show how it works. `cues.js` holds the timing, `film.js` the scenes.
- `functions/api/waitlist.js`, `schema.sql`: saves signups in a Cloudflare D1 database.

## Try it on your computer

```bash
cd website
node build.mjs --preview
npx wrangler d1 execute DB --local --file schema.sql
npx wrangler pages dev
```

Test the signup function with `node --test test.mjs`.

## Changing the clips

`public/film/` holds the finished clips. To make them again you need Chrome and ffmpeg. It takes about 2 minutes:

```bash
FFMPEG=/path/to/ffmpeg sh film/all.sh
```

For a quick look at single moments: `node film/render.mjs --out look.png --scale .33 --times 2.2,9.7,35`. Run one render at a time. The still pictures (`.jpg`) are frames taken from the videos.

The answers on the page come from `quoravolt check` and `quoravolt rules`. Update them when the rules change.

## Looking after the list

The privacy policy makes promises that someone has to keep:

- **Someone asks to leave:** `DELETE FROM waitlist WHERE email = 'their@address';`
- **Every month:** `DELETE FROM waitlist WHERE joined_at < datetime('now', '-24 months');`
- **Before using an email-sending service:** name it in `pages/privacy.html`, and put a leave link in every email.
- **When a legal page changes:** update `updated` in `details.json`.
