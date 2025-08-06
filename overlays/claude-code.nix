# overlays/claude-code.nix
self: super:
let
  version = "1.0.0";  # pin to the desired claude-code version
in {
  nodePackages = super.nodePackages // {
    claude-code = super.nodePackages.buildNodePackage rec {
      pname = "@anthropic-ai/claude-code";
      version = version;
      src = super.fetchurl {
        url    = "https://registry.npmjs.org/@anthropic-ai/claude-code/-/claude-code-${version}.tgz";
        sha256 = "<replace-with-nix-prefetch-url-sha256>";
      };
      nativeBuildInputs = [ super.nodejs-18_x ];
      doCheck = false;
      meta = with super.lib; {
        description = "Anthropic’s Claude Code CLI for terminal-based code assistance";
        homepage    = "https://github.com/anthropic-ai/claude-code";
        license     = licenses.mit;
      };
    };
  };
}
