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

          gpu = pkgs.buildFHSEnv {
            name = "gpu-dev-env";
            targetPkgs = pkgs: (with pkgs; [
              # System libraries and tools
              glibc
              glib
              stdenv.cc.cc.lib
              zlib
              libglvnd
              gdk-pixbuf
              
              # Media and system tools
              ffmpeg
              pkgconf
              libvpx
              just

              # NVIDIA and CUDA support
              cudaPackages.cudatoolkit
              cudaPackages.cudnn
              cudaPackages.nccl
              linuxPackages.nvidia_x11
              
              # Python with all ML/AI packages via Nix
              (python313Full.withPackages (ps: with ps; [
                # Core ML packages from ml-pkgs overlay
                torch
                torchvision
                torchaudio
                transformers
                accelerate
                pillow
                
                # Network and utility packages
                websockets
                prometheus-client
                av
                
                # Additional useful packages
                numpy
                scipy
                requests
                setuptools
                wheel
              ]))
              
              # SRTP/ICE/RTCP libraries from overlays
              python3Packages.pylibsrtp
              python3Packages.aioice
              python3Packages.aiortc

              # Node.js runtime and Claude Code CLI
              nodejs_20
              claude-code

              # Additional utilities
              git
              curl
              wget
            ]);
            
            multiPkgs = pkgs: (with pkgs; [ ]);
            
            runScript = pkgs.writeScript "gpu-shell" ''
              #!/bin/bash
              
              # Set CUDA environment variables
              export CUDA_HOME=${pkgs.cudaPackages.cudatoolkit}
              export CUDA_PATH=$CUDA_HOME
              export PATH=$CUDA_HOME/bin:${pkgs.claude-code}/bin:${pkgs.nodejs_20}/bin:$PATH
              export LD_LIBRARY_PATH=$CUDA_HOME/lib64:${pkgs.cudaPackages.cudnn}/lib:${pkgs.linuxPackages.nvidia_x11}/lib:$LD_LIBRARY_PATH
              export NVIDIA_VISIBLE_DEVICES=all
              export NVIDIA_DRIVER_CAPABILITIES=compute,utility
              
              # Handle potential driver version mismatch
              export __EGL_VENDOR_LIBRARY_DIRS=${pkgs.linuxPackages.nvidia_x11}/share/glvnd/egl_vendor.d
              export __GLX_VENDOR_LIBRARY_DIRS=${pkgs.linuxPackages.nvidia_x11}/share/glvnd/egl_vendor.d
              
              # Verify CUDA setup
              echo "=== CUDA Environment Check ==="
              if command -v nvidia-smi &> /dev/null; then
                nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader,nounits 2>/dev/null || echo "nvidia-smi available but driver mismatch (expected with Nix)"
              else
                echo "Warning: nvidia-smi not found"
              fi
              
              echo "CUDA_HOME: $CUDA_HOME"
              echo "LD_LIBRARY_PATH: $LD_LIBRARY_PATH"
              
              # Test PyTorch CUDA availability
              python3 -c "
import torch
print(f'PyTorch version: {torch.__version__}')
print(f'CUDA available: {torch.cuda.is_available()}')
if torch.cuda.is_available():
    print(f'CUDA version: {torch.version.cuda}')
    print(f'CUDA devices: {torch.cuda.device_count()}')
    for i in range(torch.cuda.device_count()):
        print(f'  Device {i}: {torch.cuda.get_device_name(i)}')
else:
    print('CUDA not available - this is normal with driver mismatches')
print('All Python packages installed via Nix')
" 2>/dev/null || echo "PyTorch test failed"
              
              # Load .env if present
              if [ -f .env ]; then
                set -a; source .env; set +a
              fi
              
              echo "=== Pure Nix GPU Development Environment Ready ==="
              echo "All packages managed by Nix (no pip/virtualenv)"
              echo "To test: python -c 'import torch, websockets; print(\"All imports successful\")"
              
              exec bash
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
            '';
          };
        }
      );
    in
    {
      devShells = devShellsBySystem;
    };
}
