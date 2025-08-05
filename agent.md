# Neko Agent Usage Guide for LLM Agents

This repository contains a browser automation agent that can perform web tasks through a remote browser interface. The environment is pre-configured for immediate use.

## Quick Start

**⚠️ IMPORTANT: All commands must be run within the `nix develop` shell. Always start with `nix develop` before running any other commands.**

The repository is ready to use with all necessary environment variables pre-configured in `.env`. You don't need to modify any configuration files.

### 1. Enter the Development Environment (REQUIRED)

**You MUST run this command first and keep the shell active for all subsequent operations:**

```bash
nix develop
```

This automatically loads all required environment variables and dependencies. **Do not exit this shell** - all agent commands must be run from within this nix development environment.

### 2. Run the Agent (within nix shell)

**Ensure you're in the `nix develop` shell first!** Then run the agent with a specific task:

```bash
python src/agent.py --task "your task description here"
```

Examples:
```bash
python src/agent.py --task "search for information about cats"
python src/agent.py --task "navigate to github.com and search for python projects"
python src/agent.py --task "find the latest news about AI"
```

### 3. Manual Control (if needed)

**From within the `nix develop` shell**, if you need manual control of the browser session:

```bash
python src/manual.py
```

## Just Commands (Recommended)

**⚠️ CRITICAL: You MUST run `nix develop` before using any just commands. All just commands assume you are working within the nix development shell.**

This repository includes a `justfile` with convenient commands for common tasks. Install [just](https://github.com/casey/just) if you haven't already.

### Basic Usage

**First, always enter the nix development environment:**
```bash
nix develop
```

**Then you can use these just commands (all assume you're in the nix shell):**
```bash
# Alternative way to start the nix development shell
just shell

# Launch the agent with default task (search for pics of cats)
just agent

# Launch the agent with a custom task
just agent-task "find the latest news about AI"

# Launch manual control interface
just manual
```

### Process Management

```bash
# Kill the agent if it gets stuck
just kill-agent

# Kill the manual control script
just kill-manual

# Kill both agent and manual control
just kill-all

# Show running neko processes
just ps
```

### Utilities

```bash
# Create necessary directories
just setup

# View the agent log in real-time
just log

# Clean up temporary files
just clean
```

## Available Options

The agent supports these additional flags:

- `--mode web|phone` - Set interface mode (default: web)
- `--max-steps N` - Maximum number of automation steps
- `--metrics-port PORT` - Port for metrics endpoint (default: 9000)
- `--loglevel DEBUG|INFO|WARN|ERROR` - Set logging verbosity
- `--no-audio` - Disable audio processing

## Pre-configured Paths

The following paths are already configured:
- **Logs**: `/Users/luc/projects/neko_agent/tmp/neko1.log`
- **Frame saves**: `/Users/luc/projects/neko_agent/tmp/frame.png`
- **Action saves**: `/Users/luc/projects/neko_agent/tmp/actions/`
- **Model cache**: `/Users/luc/.cache/huggingface`

## Key Features

- **Browser Automation**: Controls a remote browser instance
- **Vision-based**: Uses AI vision models to understand web pages
- **Task-oriented**: Accepts natural language task descriptions
- **Frame Capture**: Saves screenshots and action sequences
- **Metrics**: Provides performance metrics on port 9000

## Dependency Management

**⚠️ IMPORTANT: Never use pip or conda to install packages. All dependencies must be managed through the Nix flake system.**

### Adding Python Packages

To add new Python packages to the project:

1. **For packages available in nixpkgs**: Add them to the `python3.withPackages` section in `flake.nix`

2. **For packages NOT in nixpkgs**: You'll need to create a custom overlay in the `overlays/` directory, similar to how we've already created overlays for:
   - `aioice` (`overlays/aioice.nix`)
   - `aiortc` (`overlays/aiortc.nix`) 
   - `pylibsrtp` (`overlays/pylibsrtp.nix`)

### Creating Custom Overlays

If a Python package isn't available in nixpkgs, create a new overlay file in `overlays/` following the pattern of the existing overlay files. Then add the overlay import to the `overlays` list in `flake.nix`.

### After Making Changes

After modifying `flake.nix` or adding overlays:

1. Exit the current nix shell (if active): `exit`
2. Re-enter the environment: `nix develop`
3. Nix will automatically rebuild the environment with new dependencies

### Why This Approach?

- **Reproducible**: Exact same environment on all machines
- **Isolated**: No conflicts with system Python packages
- **Declarative**: All dependencies explicitly defined
- **Cacheable**: Nix can cache and reuse built packages

## Important Notes

1. **Environment**: All credentials and configuration are pre-set in `.env`
2. **Logging**: Debug-level logging is enabled by default
3. **Storage**: Frame and action data are saved locally for analysis
4. **Performance**: Uses GPU acceleration when available (MPS on macOS)

## Troubleshooting

- **FIRST: Ensure you're in the nix development shell (`nix develop`)**
- Check logs at `/Users/luc/projects/neko_agent/tmp/neko1.log`
- Verify the remote browser instance is accessible
- Use `--loglevel DEBUG` for verbose output
- If commands fail, exit and re-enter the nix shell: `exit` then `nix develop`

## Parsing Large Neko Logs

When analyzing large log files, use these efficient approaches:

### Quick Log Analysis

```bash
# Show only errors and warnings
grep -E "(ERROR|WARN)" /Users/luc/projects/neko_agent/tmp/neko1.log

# Find the last N lines of the log
tail -n 100 /Users/luc/projects/neko_agent/tmp/neko1.log

# Search for specific events
grep -i "screenshot\|action\|click\|type" /Users/luc/projects/neko_agent/tmp/neko1.log

# Show timestamped entries around a specific time
grep -A 5 -B 5 "2024-.*14:30" /Users/luc/projects/neko_agent/tmp/neko1.log
```

### Log Structure Patterns

Neko logs typically contain:
- **Frame captures**: `screenshot saved` or `frame captured`
- **User actions**: `clicking`, `typing`, `scrolling`
- **AI decisions**: `model response`, `action planned`
- **Errors**: `ERROR`, `WARN`, `failed to`
- **Performance**: `step completed in`, `response time`

### Efficient Parsing Commands

```bash
# Count actions by type
grep -o "clicking\|typing\|scrolling" /path/to/log | sort | uniq -c

# Extract AI reasoning (if logged)
grep -A 3 "model.*reasoning" /path/to/log

# Find session boundaries
grep -E "(session.*start|session.*end|connecting.*neko)" /path/to/log

# Monitor live activity
tail -f /Users/luc/projects/neko_agent/tmp/neko1.log | grep -E "(action|error|screenshot)"
```

### Performance Analysis

```bash
# Find slow operations (>5 seconds)
grep -E "[5-9]\.[0-9]+s|[0-9]{2,}\.[0-9]+s" /path/to/log

# Extract timing information
grep -o "[0-9]\+\.[0-9]\+s" /path/to/log | sort -n

# Find retries or failures
grep -c -i "retry\|attempt\|failed" /path/to/log
```

Use these commands to quickly identify issues, track agent behavior, and analyze performance without loading massive log files into text editors.

## File Structure

```
src/
├── agent.py      # Main automation agent
├── manual.py     # Manual control interface
└── ...           # Supporting modules

tmp/              # Output directory
├── neko1.log     # Agent logs
├── frame.png     # Latest frame capture
└── actions/      # Saved action sequences
```

The agent is designed to be autonomous - simply provide a clear task description and it will attempt to complete it using the remote browser interface.