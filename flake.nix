# flake.nix
{
  description = "A development environment for the Neko Agent project";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      supportedSystems = [ "x86_64-linux" "aarch64-darwin" ];
      devShellsBySystem = nixpkgs.lib.genAttrs supportedSystems (system:
        let
          pkgs = import nixpkgs {
            inherit system;
            config.allowUnfree = true;
            overlays = [
              (import ./overlays/pylibsrtp.nix)
              (import ./overlays/aioice.nix)
              (import ./overlays/aiortc.nix)
            ];
          };
        in
        {
          default = pkgs.mkShell {
            buildInputs = [
              # Media and system tools
              pkgs.ffmpeg
              pkgs.pkgconf
              pkgs.libvpx
              pkgs.just

              # Python SRTP/ICE/RTCP libraries
              pkgs.python3Packages.pylibsrtp
              pkgs.python3Packages.aioice
              pkgs.python3Packages.aiortc

              # Python AI and utility packages
              (pkgs.python3.withPackages (ps: with ps; [
                transformers
                torch
                torchvision
                pillow
                accelerate
                websockets
                prometheus-client
                av
              ]))

              # Node.js runtime and Claude Code CLI
              pkgs.nodejs_20
              pkgs.claude-code
            ];

            shellHook = ''
              if [ -f .env ]; then
                set -a; source .env; set +a
              fi
            '';
          };
        }
      );
    in
    {
      devShells = devShellsBySystem;
    };
}
