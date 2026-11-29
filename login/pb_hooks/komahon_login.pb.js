/// <reference path="../pb_data/types.d.ts" />
// Tracker login relay (KomaHon "Log in with your phone"). The e-reader asks
// for a session and shows a QR code; the phone logs in to AniList or
// MyAnimeList with this server's registered app; the e-reader picks up the
// token once. See komahon_login.js.
//
// Every route is left out of PocketBase's request log: the callback URL
// carries the OAuth code and the poll response carries the token. The
// handlers never throw (errors are logged with their URL); they answer with
// plain responses instead.
routerAdd("POST", "/api/komahon/login/start", (e) => require(`${__hooks}/komahon_login.js`).start(e),
  $apis.skipSuccessActivityLog());
routerAdd("POST", "/api/komahon/login/poll", (e) => require(`${__hooks}/komahon_login.js`).poll(e),
  $apis.skipSuccessActivityLog());
routerAdd("GET", "/api/komahon/login", (e) => require(`${__hooks}/komahon_login.js`).enter(e),
  $apis.skipSuccessActivityLog());
routerAdd("GET", "/api/komahon/login/{code}", (e) => require(`${__hooks}/komahon_login.js`).open(e),
  $apis.skipSuccessActivityLog());
routerAdd("GET", "/api/komahon/oauth/callback", (e) => require(`${__hooks}/komahon_login.js`).callback(e),
  $apis.skipSuccessActivityLog());

// Sessions expire after 10 minutes; drop expired ones (and any token in them)
// even when nobody calls the relay.
cronAdd("komahon_login_cleanup", "* * * * *", () => {
  require(`${__hooks}/komahon_login.js`).cleanup();
});
