# Debrid downloads with Sonarr and Radarr

Since tgarr 0.5.20, tgarr can act as a qBittorrent-compatible **download client** backed by a Debrid provider. Sonarr or Radarr still needs an indexer that finds releases. tgarr does not search torrent sites, provide a torrent index, or require you to submit a torrent manually.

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

## What this integration does

- Implements the qBittorrent-compatible download-client API needed by Sonarr/Radarr.
- Accepts the torrent or magnet selected by the indexer and sends it to an enabled Debrid provider.
- Downloads the resulting file data from the provider to tgarr's configured local downloads directory.
- Reports job status to Sonarr/Radarr so completed-download handling can import the files.

It does not include a torrent indexer or search engine, connect tgarr itself to a peer swarm, or seed files to peers from your machine. The Debrid provider processes the torrent on its service; network behavior and account limits depend on that provider.

For the existing Newznab indexer and SABnzbd-compatible client used for Telegram, Usenet and Internet Archive downloads, see [Sonarr / Radarr integration](sonarr.md).
