# Debrid downloads with Sonarr and Radarr

Since tgarr 0.5.20, tgarr can act as a qBittorrent-compatible **download client** backed by a Debrid provider. Sonarr or Radarr still needs an indexer that finds releases. tgarr has no torrent index of its own and no box to paste a torrent or magnet into. Since 0.5.21 it can also search your own Jackett or Prowlarr for books and music (see below).

The flow is:

```text
Your torrent indexer → Sonarr/Radarr → tgarr download client → Debrid provider
                                                    ↓
                                      files downloaded to this machine
                                                    ↓
                                          Sonarr/Radarr imports
```

## Supported providers

tgarr currently supports Real-Debrid, AllDebrid, Premiumize and TorBox. You need an account and API token for at least one provider. Provider plan requirements, availability, fair-use limits and supported content are set by each provider.

In tgarr, open **Settings → Debrid**, enter the provider API token, and check the provider to enable it. You can enable more than one provider. Only checked providers with a saved token are used; unchecking a provider keeps its saved settings.

In the **In Sonarr and Radarr** section, set a download-client username and password. These credentials authenticate *arr to tgarr; they are not your Debrid account credentials. The configured credentials are shared by Sonarr and Radarr.

## Configure Sonarr or Radarr

### 1. Keep a torrent indexer in *arr

Configure the indexer you use (for example, Jackett/Torznab) in Sonarr or Radarr. This indexer supplies search results and the torrent or magnet. tgarr does not replace or proxy the indexer.

### 2. Add tgarr as a qBittorrent download client

In Sonarr or Radarr, open **Settings → Download Clients → Add → qBittorrent** and enter:

| Field | Value |
|---|---|
| Host | The tgarr host reachable from Sonarr/Radarr |
| Port | `8765` by default (`TGARR_PORT` if changed) |
| Use SSL | Match how Sonarr/Radarr reaches tgarr |
| URL Base | `/debrid` |
| Username | The download-client username from tgarr's Debrid settings |
| Password | The download-client password from tgarr's Debrid settings |
| Category | Any category you prefer, such as `tv` or `movies` |

Use the same host, port and credentials shown under **Settings → Debrid → In Sonarr and Radarr**. Save, then use Sonarr/Radarr's **Test** button.

### 3. Make the completed files visible to *arr

tgarr downloads completed files beneath its `TGARR_DOWNLOADS` directory, under `tgarr/debrid-<torrent-hash>/`. Sonarr/Radarr must be able to access that same directory to import the files.

For containers on the same machine, mount the same host downloads directory into both tgarr and Sonarr/Radarr at the same path where possible. If the path differs, configure a **Remote Path Mapping** in Sonarr/Radarr. For separate machines, share the directory (for example, with NFS or SMB) and map tgarr's reported path to the local mount. The tgarr settings page also displays this path-mapping reminder.

## Monitor downloads

When at least one Debrid provider is enabled, the **Downloads → Debrid** tab shows Debrid jobs and their local download progress. Sonarr/Radarr also shows the job in its activity queue. Once tgarr has downloaded the files, *arr imports them according to its normal library settings.

## Slots that stop moving

Some providers allow only a few torrents at a time. A torrent without seeders would hold its slot for ever, so tgarr gives the slot back: a torrent that made no progress for 2 hours while another one of the same account waits (30 minutes when the provider itself reports it as stalled), or for 24 hours in any case, is removed at the provider and its job is marked failed. This happens only when the provider answered within the last 20 minutes and still reports the same progress; a provider that does not answer is not taken as a stalled torrent. Jobs you delete in *arr are removed at the provider too. This works with TorBox and Real-Debrid.

## Books and music

Sonarr and Radarr do not handle magazines, books or albums. For these, tgarr can ask your own Jackett or Prowlarr and put the result on its own shelves:

1. Open **Settings → Debrid** and enter the Torznab feed address and API key of your Jackett or Prowlarr. A Jackett "all" feed is searched site by site.
2. Open **Downloads → Debrid → Find books and music**, choose books, adult books or music, and search. Results appear as each site answers.
3. Choose a result. A pack with many files first asks which files you want; the list is sorted by path. After a pack has finished, the **files** link lets you fetch more files from it.
4. Finished files appear in tgarr's library under **From Debrid** (adult books under **From Debrid (18+)**).

Only books and music are searched this way. Films and series still come from the indexer you set up in Sonarr or Radarr. With many downloads, the Debrid tab shows 50 jobs per page and can be filtered by name and by state.

## What this integration does

- Implements the qBittorrent-compatible download-client API needed by Sonarr/Radarr.
- Accepts the torrent or magnet selected by the indexer and sends it to an enabled Debrid provider.
- Downloads the resulting file data from the provider to tgarr's configured local downloads directory.
- Reports job status to Sonarr/Radarr so completed-download handling can import the files.

It does not include a torrent index, connect tgarr itself to a peer swarm, or seed files to peers from your machine. The Debrid provider processes the torrent on its service; network behavior and account limits depend on that provider.

For the existing Newznab indexer and SABnzbd-compatible client used for Telegram, Usenet and Internet Archive downloads, see [Sonarr / Radarr integration](sonarr.md).
