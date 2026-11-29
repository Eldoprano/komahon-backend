/// <reference path="../pb_data/types.d.ts" />
// Device logs keep no IP address at all, not even a hash (a hashed IPv4 is
// brute-forced in seconds). Drops device_logs.ip_hash and its index, drops
// PocketBase's rate-limit rule for the upload (its refusals were logged with
// the IP; hub_logs.js now limits per IP in memory), and deletes earlier
// uploads' entries from PocketBase's request log.
migrate((app) => {
  const col = app.findCollectionByNameOrId("device_logs");
  col.indexes = col.indexes.filter((i) => i.indexOf("idx_device_logs_ip") === -1);
  col.fields.removeByName("ip_hash");
  app.save(col);

  const settings = app.settings();
  settings.rateLimits.rules = settings.rateLimits.rules.filter((r) => r.label !== "POST /api/hub/public/logs");
  app.save(settings);

  try {
    app.auxDB().newQuery("DELETE FROM _logs WHERE json_extract(data, '$.url') LIKE '/api/hub/public/logs%'").execute();
  } catch (_) {}
}, (app) => {
  const col = app.findCollectionByNameOrId("device_logs");
  col.fields.add(new TextField({ name: "ip_hash", max: 64, hidden: true }));
  col.indexes = col.indexes.concat(["CREATE INDEX idx_device_logs_ip ON device_logs (ip_hash, created)"]);
  app.save(col);
  const settings = app.settings();
  settings.rateLimits.rules = settings.rateLimits.rules.concat([
    { label: "POST /api/hub/public/logs", audience: "@guest", duration: 3600, maxRequests: 10 },
  ]);
  app.save(settings);
});
