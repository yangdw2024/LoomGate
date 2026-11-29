cask "loomgate" do
  version "2.0.0"
  sha256 :no_check # Replace with SHA-256 of LoomGate_2.0.0_aarch64.dmg after release

  url "https://github.com/yangdw2024/LoomGate/releases/download/v2.0.0/LoomGate_2.0.0_aarch64.dmg"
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
