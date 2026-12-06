"""Debrid settings; untranslated languages fall back to English."""
_ZH={
 'Pending':('等待中','等待中'),
 'URL Base':('URL 基础路径','URL 基礎路徑'),
 'Providers':('服务商','服務商'),
 'Token saved':('已保存令牌','已儲存權杖'),
 'Token not set':('尚未配置令牌','尚未設定權杖'),
 'Clear saved token':('清除已保存的令牌','清除已儲存的權杖'),
 'Only checked providers with a saved token are used. Unchecking keeps their settings.':
  ('仅使用已勾选且已配置令牌的服务商。取消勾选后，配置仍会保留。','僅使用已勾選且已設定權杖的服務商。取消勾選後，設定仍會保留。'),
 'Coming soon':('即将支持','即將支援'),
 'Provider API token':('服务商 API 令牌','服務商 API 權杖'),
 'Use your Debrid account to download releases selected by Sonarr or Radarr. Your indexer supplies the releases; tgarr downloads the files to this machine.':
  ('使用你的 Debrid 账户下载 Sonarr 或 Radarr 选中的资源。资源由你的索引器提供，tgarr 将文件下载到本机。','使用你的 Debrid 帳戶下載 Sonarr 或 Radarr 選中的資源。資源由你的索引器提供，tgarr 將檔案下載到本機。'),
 'Leave blank to keep token':('留空保留令牌','留空保留權杖'),
 'Enter API token':('输入 API 令牌','輸入 API 權杖'),
 'Download client username':('下载客户端用户名','下載用戶端使用者名稱'),
 'Download client password':('下载客户端密码','下載用戶端密碼'),
 'Leave empty to keep the saved password':('留空则保留已保存的密码','留空則保留已儲存的密碼'),
 'Get your Real-Debrid API token':('获取 Real-Debrid API 令牌','取得 Real-Debrid API 權杖'),
 'Sign up for Real-Debrid (affiliate link)':('注册 Real-Debrid（推广链接）','註冊 Real-Debrid（推廣連結）'),
 'Sign up for TorBox (affiliate link)':('注册 TorBox（推广链接）','註冊 TorBox（推廣連結）'),
 'Add qBittorrent as a download client, using the username and password below. Keep your existing torrent indexer.':
  ('添加 qBittorrent 下载客户端，填写下面的用户名和密码。保留已有的种子索引器。','新增 qBittorrent 下載用戶端，填寫下面的使用者名稱和密碼。保留既有的種子索引器。'),
 'Host and port':('主机和端口','主機與連接埠'),
 'If the download path differs between containers, configure a remote path mapping in Sonarr or Radarr.':
  ('如果容器之间的下载路径不同，请在 Sonarr 或 Radarr 中配置远程路径映射。','如果容器之間的下載路徑不同，請在 Sonarr 或 Radarr 中設定遠端路徑對應。'),
 'Could not save. Check the account fields.':('保存失败，请检查账户信息。','儲存失敗，請檢查帳戶資訊。'),
 'Download releases from your indexer through your Real-Debrid account.':
  ('通过你的 Real-Debrid 账户下载索引器中的资源。','透過你的 Real-Debrid 帳戶下載索引器中的資源。'),
 'Debrid':('Debrid','Debrid'),
 'choose files':('选择文件','選擇檔案'),
 'select all':('全选','全選'),
 'select none':('全不选','全不選'),
 'filter':('筛选','篩選'),
 'fetch the chosen files':('下载选中的文件','下載選取的檔案'),
 'the choice is made':('已选好文件','已選好檔案'),
}
T={english:(zh[0],zh[1],*(english for _ in range(9))) for english,zh in _ZH.items()}
