# Waitlist website

Plain HTML, CSS and JavaScript, with a small signup function. Made for Cloudflare Pages, whose free plan is enough to start.

- `details.json`: who runs the site, for the legal pages. It stays out of this public repository. On Cloudflare the same text goes in a `SITE_DETAILS` setting. The site will not build without one of them.
- `pages/`, `layout.html`, `public/`: the site itself.
- `film/`: draws the short clips that show how it works. `cues.js` holds the timing, `film.js` the scenes.
- `functions/api/waitlist.js`, `schema.sql`: saves signups in Supabase.

## Try it on your computer

Put `SUPABASE_URL=` and `SUPABASE_SECRET_KEY=` in `website/.dev.vars`, which git ignores. Then:

```bash
cd website
node build.mjs --preview
npx wrangler pages dev dist
```

Test the signup function with `node --test test.mjs`.

## Put it online

1. **Supabase:** in the main Quoravolt project, open the SQL editor and run [schema.sql](schema.sql).
2. **Cloudflare:** in the Pages project, set the root directory to `website`, the build command to `node build.mjs` and the output directory to `dist`.
3. Under variables and secrets, add these as secrets: `SUPABASE_URL`, `SUPABASE_SECRET_KEY` (a secret key, never the publishable one) and `SITE_DETAILS` (the contents of `details.json`).
4. Deploy, then join the waitlist on the live page and check that a row appears in Supabase.

Supabase pauses free projects that go unused for about a week, and signups fail while it is paused. The [waitlist workflow](../.github/workflows/waitlist.yml) contacts the database once a day to prevent that, and fails if the database does not answer. GitHub turns the schedule off after 60 days without a commit; turn it back on under Actions.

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
- **Every month:** `DELETE FROM waitlist WHERE joined_at < now() - interval '24 months';`
- **Before using an email-sending service:** name it in `pages/privacy.html`, and put a leave link in every email.
- **When a legal page changes:** update `updated` in `details.json`.
