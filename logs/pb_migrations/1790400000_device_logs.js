/// <reference path="../pb_data/types.d.ts" />
// Logs sent from apps on a device (KomaHon on a Kobo: More -> Send logs).
// Every rule is null: only superusers can list or read them. Visitors only
// reach POST /api/hub/public/logs (hub_logs.pb.js), which caps the size,
// limits uploads per IP and returns a short code like KH-7Q4M. Logs are
// deleted 30 days after upload (cron in hub_logs.pb.js).
migrate((app) => {
  app.save(new Collection({
    type: "base",
    name: "device_logs",
    fields: [
      { name: "code", type: "text", required: true, min: 7, max: 7, pattern: "^KH-[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{4}$" },
      { name: "app", type: "text", max: 40 },
      { name: "version", type: "text", max: 120 },
      { name: "device", type: "text", max: 120 },
      { name: "info", type: "json", maxSize: 32 * 1024 },
      { name: "log", type: "text", max: 700000 },
      { name: "size", type: "number", onlyInt: true, min: 0 },
      // sha256 of the uploader's IP, for the per-IP limit. Hidden from the API.
      { name: "ip_hash", type: "text", max: 64, hidden: true },
      { name: "created", type: "autodate", onCreate: true },
    ],
    indexes: [
      "CREATE UNIQUE INDEX idx_device_logs_code ON device_logs (code)",
      "CREATE INDEX idx_device_logs_created ON device_logs (created)",
      "CREATE INDEX idx_device_logs_ip ON device_logs (ip_hash, created)",
    ],
  }));

  const settings = app.settings();
  settings.rateLimits.enabled = true;
  settings.rateLimits.rules = settings.rateLimits.rules.concat([
    { label: "POST /api/hub/public/logs", audience: "@guest", duration: 3600, maxRequests: 10 },
  ]);
  app.save(settings);
}, (app) => {
  try { app.delete(app.findCollectionByNameOrId("device_logs")); } catch (_) {}
  const settings = app.settings();
  settings.rateLimits.rules = settings.rateLimits.rules.filter((r) => r.label !== "POST /api/hub/public/logs");
  app.save(settings);
});
