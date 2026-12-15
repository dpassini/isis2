# Changelog

## 0.2.0
- Check-in with hardware inventory, wait mode (polls the web app for work), per-action status reports.
- systemd unit is now Type=simple (the agent runs until told otherwise).
- Version is read from /etc/hm-version, stamped at build time.
