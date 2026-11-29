/// <reference path="../pb_data/types.d.ts" />
// Device logs: apps upload a redacted log and get a short code (KH-7Q4M);
// only the hub owner can read it. See hub_logs.js and the device_logs migration.

// Not in PocketBase's request log (it would keep the sender's IP for days).
// No bodyLimit middleware: its refusal is an error, and errors are logged.
// upload() checks Content-Length itself and refuses with a plain response.
routerAdd("POST", "/api/hub/public/logs", (e) => require(`${__hooks}/hub_logs.js`).upload(e),
  $apis.skipSuccessActivityLog());
routerAdd("GET", "/api/hub/logs", (e) => require(`${__hooks}/hub_logs.js`).list(e));
routerAdd("GET", "/api/hub/logs/{code}", (e) => require(`${__hooks}/hub_logs.js`).read(e));

// Logs are deleted 30 days after upload.
cronAdd("hub_logs_cleanup", "23 * * * *", () => {
  require(`${__hooks}/hub_logs.js`).cleanup($app);
});
