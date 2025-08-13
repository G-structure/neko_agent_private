# flake.nix
{
  description = "A development environment for the Neko Agent project";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    ml-pkgs.url = "github:nixvital/ml-pkgs";
  };

  outputs = { self, nixpkgs, ml-pkgs }:
    let
      supportedSystems = [ "x86_64-linux" "aarch64-darwin" ];
      devShellsBySystem = nixpkgs.lib.genAttrs supportedSystems (system:
        let
          pkgs = import nixpkgs {
            inherit system;
            config.allowUnfree = true;
            config.cudaSupport = true;
            overlays = [
              (import ./overlays/pylibsrtp.nix)
              (import ./overlays/aioice.nix)
              (import ./overlays/aiortc.nix)
              ml-pkgs.overlays.torch-family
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
              (pkgs.python13.withPackages (ps: with ps; [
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
              pkgs.nodePackages.npm
            ];

            shellHook = ''
              if [ -f .env ]; then
                set -a; source .env; set +a
              fi

              export NPM_CONFIG_PREFIX=$PWD/.npm-global
              export PATH=$NPM_CONFIG_PREFIX/bin:$PATH

              if [ ! -x "$NPM_CONFIG_PREFIX/bin/codex" ]; then
                echo "Installing OpenAI Codex CLI..."
                npm install -g @openai/codex
              fi
            '';
          };

          gpu = pkgs.mkShell {
            packages = with pkgs; [
              # Media and system tools
              ffmpeg
              pkgconf
              libvpx
              just

              # NVIDIA and CUDA support (align with driver CUDA 12.8)
              cudaPackages_12_8.cudatoolkit
              cudaPackages_12_8.cudnn
              cudaPackages_12_8.nccl

              # Python with all ML/AI packages via Nix
              (python3.withPackages (ps: [
                # PyTorch binary wheels with CUDA support
                ps."torch-bin"
                ps."torchvision-bin"
                ps."torchaudio-bin"
                ps.transformers
                (ps.accelerate.override { torch = ps."torch-bin"; })
                ps.pillow

                # Network and utility packages
                ps.websockets
                ps."prometheus-client"
                ps.av

                # SRTP/ICE/RTCP libraries from overlays
                pkgs.python3Packages.pylibsrtp
                pkgs.python3Packages.aioice
                pkgs.python3Packages.aiortc

                # Additional useful packages
                ps.numpy
                ps.scipy
                ps.requests
                ps.setuptools
                ps.wheel
              ]))

              # Node.js runtime and Claude Code CLI
              nodejs_20
              claude-code
              nodePackages.npm

              # Additional utilities
              git
              curl
              wget
            ];

            shellHook = ''
              # Load .env if present
              if [ -f .env ]; then
                set -a; source .env; set +a
              fi

              # Set up npm for codex
              export NPM_CONFIG_PREFIX=$PWD/.npm-global
              export PATH=$NPM_CONFIG_PREFIX/bin:$PATH

              # Set CUDA environment variables
              export CUDA_HOME=${pkgs.cudaPackages_12_8.cudatoolkit}
              export CUDA_PATH=$CUDA_HOME
              export PATH=$CUDA_HOME/bin:${pkgs.claude-code}/bin:${pkgs.nodejs_20}/bin:$NPM_CONFIG_PREFIX/bin:$PATH
              # Only add CUDA + cuDNN libs; rely on host libcuda from system/driver
              export LD_LIBRARY_PATH=$CUDA_HOME/lib64:${pkgs.cudaPackages_12_8.cudnn}/lib:$LD_LIBRARY_PATH
              export NVIDIA_VISIBLE_DEVICES=all
              export NVIDIA_DRIVER_CAPABILITIES=compute,utility
              export CUDA_MODULE_LOADING=LAZY
              export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

              # Quick CUDA + PyTorch check (non-fatal)
              python - <<'PY'
import os
try:
    import torch
    print(f"PyTorch: {torch.__version__}, CUDA available: {torch.cuda.is_available()}")
    print(f"CUDA build: {getattr(torch.version, 'cuda', None)}")
    if torch.cuda.is_available():
        print(f"Devices: {torch.cuda.device_count()}")
        print(f"cuDNN: {torch.backends.cudnn.version()}")
        try:
            print('Device 0:', torch.cuda.get_device_name(0))
        except Exception as e:
            print('Device name failed:', e)
    else:
        print('LD_LIBRARY_PATH:', os.environ.get('LD_LIBRARY_PATH', "")[:200])
except Exception as e:
    print(f"PyTorch check skipped: {e}")
try:
    import websockets
    print("websockets import OK")
except Exception as e:
    print(f"websockets import failed: {e}")
PY

              # Install codex if not present
              if [ ! -x "$NPM_CONFIG_PREFIX/bin/codex" ]; then
                echo "Installing OpenAI Codex CLI..."
                npm install -g @openai/codex
              fi
            '';
          };

          neko = pkgs.mkShell {
            buildInputs = [
              # Docker and container tools
              pkgs.colima
              pkgs.docker
              pkgs.docker-buildx
              pkgs.docker-compose

              # Utilities
              pkgs.curl
              pkgs.jq

              # Node.js and npm for codex
              pkgs.nodejs_20
              pkgs.nodePackages.npm

              # Neko services management script
              (pkgs.writeShellScriptBin "neko-services" ''
                COMPOSE_FILE="${./docker-compose.yml}"

                # Ensure Colima is running
                ensure_colima() {
                  if ! ${pkgs.colima}/bin/colima status >/dev/null 2>&1; then
                    echo "Starting Colima..."
                    ${pkgs.colima}/bin/colima start --vm-type vz --cpu 2 --memory 4 --mount-type sshfs --mount "~:w"
                    sleep 5
                  fi
                  export DOCKER_HOST="unix://$(readlink -f ~/.colima/default/docker.sock)"
                }

                case "$1" in
                  up)
                    echo "Starting Neko browser service..."
                    ensure_colima
                    ${pkgs.docker-compose}/bin/docker-compose -f "$COMPOSE_FILE" up -d
                    echo "Neko browser available at http://localhost:8080"
                    echo "Default credentials: neko / admin"
                    ;;
                  down)
                    echo "Stopping Neko browser service..."
                    ${pkgs.docker-compose}/bin/docker-compose -f "$COMPOSE_FILE" down
                    ;;
                  restart)
                    echo "Restarting Neko browser service..."
                    ensure_colima
                    ${pkgs.docker-compose}/bin/docker-compose -f "$COMPOSE_FILE" restart
                    ;;
                  pull)
                    echo "Pulling latest Neko image..."
                    ensure_colima
                    ${pkgs.docker-compose}/bin/docker-compose -f "$COMPOSE_FILE" pull
                    ;;
                  logs)
                    ${pkgs.docker-compose}/bin/docker-compose -f "$COMPOSE_FILE" logs -f ''${2:-}
                    ;;
                  ps)
                    ${pkgs.docker-compose}/bin/docker-compose -f "$COMPOSE_FILE" ps
                    ;;
                  status)
                    echo "=== Colima Status ==="
                    if ${pkgs.colima}/bin/colima status >/dev/null 2>&1; then
                      ${pkgs.colima}/bin/colima status
                    else
                      echo "Colima not running"
                    fi
                    echo ""
                    echo "=== Neko Service ==="
                    ensure_colima
                    ${pkgs.docker-compose}/bin/docker-compose -f "$COMPOSE_FILE" ps
                    ;;
                  update)
                    echo "Updating Neko service (pull + restart)..."
                    ensure_colima
                    ${pkgs.docker-compose}/bin/docker-compose -f "$COMPOSE_FILE" pull
                    ${pkgs.docker-compose}/bin/docker-compose -f "$COMPOSE_FILE" up -d
                    ;;
                  run-docker)
                    echo "Running Neko with direct docker command..."
                    ensure_colima
                    bash "$COMPOSE_FILE"
                    ;;
                  *)
                    echo "Usage: neko-services {up|down|restart|pull|logs|ps|status|update|run-docker}"
                    echo ""
                    echo "Commands:"
                    echo "  up         - Start Neko browser service"
                    echo "  down       - Stop Neko browser service"
                    echo "  restart    - Restart Neko browser service"
                    echo "  pull       - Pull latest Neko image"
                    echo "  logs       - Follow logs"
                    echo "  ps         - Show running containers"
                    echo "  status     - Show Colima and service status"
                    echo "  update     - Pull latest image and restart service"
                    echo "  run-docker - Run using direct docker command"
                    echo ""
                    echo "Neko browser will be available at: http://localhost:8080"
                    echo "Default credentials: neko / admin (or set NEKO_USER/NEKO_PASS)"
                    exit 1
                    ;;
                esac
              '')
            ];

            shellHook = ''
              echo "Neko Docker environment loaded!"
              echo "Available commands:"
              echo "  neko-services up    - Start Neko browser"
              echo "  neko-services down  - Stop Neko browser"
              echo "  neko-services logs  - View logs"
              echo "  neko-services status - Check status"
              echo ""
              echo "Neko will be available at: http://localhost:8080"

              # Set Docker host for Colima
              export DOCKER_HOST="unix://$HOME/.colima/default/docker.sock"

              # Set up npm for codex
              export NPM_CONFIG_PREFIX=$PWD/.npm-global
              export PATH=$NPM_CONFIG_PREFIX/bin:$PATH

              # Install codex if not present
              if [ ! -x "$NPM_CONFIG_PREFIX/bin/codex" ]; then
                echo "Installing OpenAI Codex CLI..."
                npm install -g @openai/codex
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
