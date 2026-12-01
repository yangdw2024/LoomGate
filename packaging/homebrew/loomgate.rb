cask "loomgate" do
  version "2.1.0"
  sha256 "e2df44b1b72f6a20024e179e0fa011bb9d38807b9d55aee594a69bd70147039d"

  url "https://github.com/yangdw2024/LoomGate/releases/download/v2.1.0/LoomGate_2.1.0_aarch64.dmg"
  name "LoomGate"
  desc "Edge-Cloud Hybrid Microkernel AI Gateway with KV-cache pinning and live traffic inspector"
  homepage "https://github.com/yangdw2024/LoomGate"

  livecheck do
    url :url
    strategy :github_latest
  end

  depends_on arch: :arm64
  depends_on macos: ">= :ventura"

  app "LoomGate.app"

  zap trash: [
    "~/Library/Application Support/com.loomgate.desktop",
    "~/Library/Caches/com.loomgate.desktop",
    "~/Library/Preferences/com.loomgate.desktop.plist",
  ]
end
