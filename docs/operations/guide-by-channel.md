# Programme guide by channel, and logos kept on the device

## Why

A publication used to be one file. Clients load it whole and refuse it above 8 MB
compressed or 32 MB decoded; the limits protect small devices from exhausting their
memory. The publisher enforced the same limits, so a guide that grew past them stopped
being published at all. Released clients keep both the file and the limits.

## Server

`epg_store.publish` writes, for each publication:

- `snapshots/<sha>.json.gz`: the complete guide, for released clients. If it would exceed
  their limits it is shortened (days ahead first, then history) and publication goes on.
  Every channel keeps at least its next programme.
- `snapshots/<sha>.json.gz`: the channel list, named in the manifest as `channelList`.
  Its digest changes only when channels are added, removed or change source.
- `programmes/<snapshot sha>.sqlite3`: every programme, compressed per channel. Only the
  active publication and the one before it are kept.

`GET /api/v1/epg/programmes?channels=<key>,…` returns up to 48 channels of the active
publication. A key is the first 32 hexadecimal digits of the SHA-256 of the channel ID.
Access rules are those of the other guide addresses.

## Client

- The manifest is checked as before. The channel list is downloaded when its digest changes.
- Programmes are fetched when a channel is shown or played (`ProgrammeLoader`), gathered
  into requests of at most 48 channels, and stored in the local database.
- Stored programmes are used until the channel has nothing left to come or they are six
  hours old. Even then nothing is fetched while the server still serves the same publication.
- Programmes that ended more than 48 hours ago are deleted, also without a connection.
- A server whose manifest has no `channelList` is used the old way.
- Finding channels by the title of what is on covers the programmes stored on the device.

Logos (`LogoStore`) are kept in the app's cache folder, `logos`, up to 128 MB. After 30 days
a logo is still shown at once and renewed in the background.

## Deployment

Server first or client first both work. `tools/deploy_route_maintenance.py` installs the
files and restarts `bobtv-epg-api.service`; the first publication afterwards offers the
channel list. A rollback needs no data change: older code ignores the extra field and files.
