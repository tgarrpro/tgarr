"""Settings -> Sonarr and Radarr; untranslated languages fall back to English."""
_ZH={
 'Sonarr and Radarr':('Sonarr 和 Radarr','Sonarr 和 Radarr'),
 'Ask Sonarr and Radarr how many episodes a series has, and tell them when a Debrid download failed.':
  ('向 Sonarr 和 Radarr 查询一部剧有多少集，并在 Debrid 下载失败时通知它们。','向 Sonarr 和 Radarr 查詢一部劇有多少集，並在 Debrid 下載失敗時通知它們。'),
 'Optional. Sonarr and Radarr already reach tgarr as an indexer and a download client. With their address and API key, tgarr can also ask them two things:':
  ('可选。Sonarr 和 Radarr 已经把 tgarr 当作索引器和下载客户端来用。填上它们的地址和 API 密钥后，tgarr 还能向它们做两件事：',
   '選用。Sonarr 和 Radarr 已經把 tgarr 當作索引器和下載用戶端來用。填上它們的位址和 API 金鑰後，tgarr 還能向它們做兩件事：'),
 "How many episodes a series has. A bot's set of links that runs past the last episode is cut differently, and is no longer offered as episodes of that series.":
  ('查询一部剧共有多少集。机器人的某一套链接如果编号超过了最后一集，说明它的分集方式不同，就不再当作这部剧的分集提供。',
   '查詢一部劇共有多少集。機器人的某一套連結如果編號超過了最後一集，說明它的分集方式不同，就不再當作這部劇的分集提供。'),
 'When a Debrid provider gives a download up, tgarr takes it out of their queue as failed. Sonarr or Radarr then looks for another release, if it is set to redownload failed downloads.':
  ('Debrid 服务商放弃某个下载时，tgarr 会把它从队列中标记为失败并移除。如果 Sonarr 或 Radarr 开启了“失败后重新下载”，它们会自动另找一个版本。',
   'Debrid 服務商放棄某個下載時，tgarr 會把它從佇列中標記為失敗並移除。如果 Sonarr 或 Radarr 開啟了「失敗後重新下載」，它們會自動另找一個版本。'),
 'Address':('地址','位址'),
 'API key':('API 密钥','API 金鑰'),
 'Connected':('已连接','已連線'),
 'Not connected':('未连接','未連線'),
 'Leave blank to keep the saved key':('留空则保留已保存的密钥','留空則保留已儲存的金鑰'),
 'Paste the API key':('粘贴 API 密钥','貼上 API 金鑰'),
 'Clear the saved key':('清除已保存的密钥','清除已儲存的金鑰'),
 'The API key is in Sonarr and Radarr under Settings, General.':('API 密钥在 Sonarr 和 Radarr 的“设置 - 通用”里。','API 金鑰在 Sonarr 和 Radarr 的「設定 - 一般」裡。'),
 'That address is not one tgarr can use. It starts with http:// or https://.':('这个地址 tgarr 用不了。地址要以 http:// 或 https:// 开头。','這個位址 tgarr 用不了。位址要以 http:// 或 https:// 開頭。'),
 'That does not look like an API key.':('这看起来不是 API 密钥。','這看起來不是 API 金鑰。'),
 'It could not be reached at this address.':('在这个地址上连接不到它。','在這個位址上連線不到它。'),
 'The API key was refused.':('API 密钥被拒绝。','API 金鑰被拒絕。'),
 'The answer did not come from Sonarr or Radarr.':('回应不是来自 Sonarr 或 Radarr。','回應不是來自 Sonarr 或 Radarr。'),
 'Could not save.':('未能保存。','未能儲存。'),
}
T={english:(zh[0],zh[1],*(english for _ in range(9))) for english,zh in _ZH.items()}
