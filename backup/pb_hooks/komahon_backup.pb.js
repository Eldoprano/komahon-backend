/// <reference path="../pb_data/types.d.ts" />
// Backup drop (KomaHon "Restore from your phone"): the phone uploads a Mihon
// backup it encrypted in the browser; the e-reader fetches, decrypts and
// restores it, and the server deletes it. See komahon_backup.js.
//
// Every route is left out of PocketBase's request log, and handlers answer
// with plain responses instead of throwing (errors are logged with their URL).
routerAdd("POST", "/api/komahon/backup/start", (e) => require(`${__hooks}/komahon_backup.js`).start(e),
  $apis.skipSuccessActivityLog());
routerAdd("POST", "/api/komahon/backup/poll", (e) => require(`${__hooks}/komahon_backup.js`).poll(e),
  $apis.skipSuccessActivityLog());
routerAdd("GET", "/api/komahon/backup/fetch", (e) => require(`${__hooks}/komahon_backup.js`).fetch(e),
  $apis.skipSuccessActivityLog());
routerAdd("POST", "/api/komahon/backup/done", (e) => require(`${__hooks}/komahon_backup.js`).done(e),
  $apis.skipSuccessActivityLog());
routerAdd("GET", "/api/komahon/backup/app.js", (e) => require(`${__hooks}/komahon_backup.js`).script(e),
  $apis.skipSuccessActivityLog());
routerAdd("GET", "/api/komahon/backup/{code}", (e) => require(`${__hooks}/komahon_backup.js`).open(e),
  $apis.skipSuccessActivityLog());
routerAdd("POST", "/api/komahon/backup/{code}", (e) => require(`${__hooks}/komahon_backup.js`).upload(e),
  $apis.skipSuccessActivityLog());

// Expired sessions and leftover uploads (e.g. after a restart) are deleted.
cronAdd("komahon_backup_cleanup", "* * * * *", () => {
  require(`${__hooks}/komahon_backup.js`).cleanup();
});
