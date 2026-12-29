# The waitlist page

`public` holds the page, and `functions/api/waitlist.js` saves each answer in a Cloudflare D1 database. There is nothing to build, but `check.mjs` stops a deploy while the privacy policy still has blanks.

## Put it online

First, fill in anything still highlighted in [public/privacy.html](public/privacy.html), and remove the `<mark>` tags around it. Then, in the Cloudflare dashboard:

1. **Create the database.** Make a D1 database called `quoravolt-waitlist`, open its console and run [schema.sql](schema.sql).
2. **Create the site.** Make a Pages project from the GitHub repository. Set the root directory to `site`, set the build command to `node check.mjs`, and set the output directory to `public`.
3. **Connect them.** In the project's settings, add a D1 binding named `DB` that points at the database. Redeploy so it takes effect.
4. **Add the domain.** Under custom domains, add `quoravolt.in`.
5. **Slow down spam.** In the domain's security rules, limit how often one address can call `/api/waitlist`.

Then send one answer through the live form and check that it was saved:

```sql
SELECT * FROM waitlist ORDER BY joined_at DESC;
```

## Change it

- Test the form's code: `node --test site/waitlist.test.mjs` (Node 22.13 or newer)
- Redraw the demo: `python site/make_demo.py`
