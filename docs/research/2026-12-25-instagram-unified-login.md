# Instagram posting: Unified Login, and Buffer's free API key (25 Dec 2026)

Read from the official pages; none of it was tried with a real account.

- Newly created Meta apps can't set up "Instagram API with Instagram Login" any more. They get **Unified Login**. Older
  set-ups keep working with no end date.
  https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/migration-guide
- Unified Login uses `graph.facebook.com` and the permissions `instagram_basic` and `instagram_content_publish`. No
  Facebook Page is needed. In Arthur that is `IG_LOGIN=facebook`. The account id comes from
  `GET /me/assigned_instagram_accounts`.
- For your own account: the app belongs to a business portfolio, the Instagram account is added as an Instagram Tester
  and accepts under Settings > Website permissions > Apps and websites > Tester Invites, then "Generate token" (shown
  once). Standard Access is enough for people with a role on the app; the page describes this as testing.
  https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-unified-login/get-started
- Pictures must be on a public address when Instagram fetches them; the account must be a professional one.
  https://developers.facebook.com/documentation/instagram-platform/content-publishing
- Buffer: the free plan includes one personal API key, 1,000 requests per channel every 30 days.
  https://support.buffer.com/article/859-does-buffer-have-an-api
- Not found out: how long the generated token lasts, and whether trending audio works with a Unified Login token.
