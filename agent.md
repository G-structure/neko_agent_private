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

## Python Development Standards

**MANDATORY: All Python code in this project MUST follow these standards.**

### Documentation Requirements

**YOU MUST:**

1. **Write docstrings for ALL modules, classes, functions, and methods** (PEP 257)
   - Place docstrings as the first statement after the definition
   - Use triple double quotes: `"""`
   - One-line docstrings: Keep opening and closing quotes on same line
   - Multi-line docstrings: Closing quotes on separate line

2. **Use reStructuredText format in all docstrings** (PEP 287)
   - Use proper rST syntax for headings, lists, and cross-references
   - Enable Sphinx documentation generation
   - Include parameter types and return values

3. **Follow PEP 8 docstring formatting rules**
   - Wrap docstrings at 72 characters maximum
   - Place closing triple quotes on their own line for multi-line docstrings
   - Use imperative mood: "Return the result" not "Returns the result"

4. **Include interactive examples in docstrings using doctest**
   - Embed executable code examples in docstrings
   - Verify examples run correctly with `python -m doctest`

**EXAMPLE:**
```python
def calculate_area(radius: float) -> float:
    """Calculate the area of a circle.

    This function computes the area using the formula π × r².

    :param radius: The radius of the circle in units
    :type radius: float
    :returns: The area of the circle
    :rtype: float
    :raises ValueError: If radius is negative

    .. note::
       This function assumes a perfect circle.

    Example:
        >>> calculate_area(5.0)
        78.53981633974483
        >>> calculate_area(0)
        0.0
    """
```

### Package Configuration Requirements

**YOU MUST configure `pyproject.toml` according to these PEPs:**

1. **[build-system] table** (PEP 518)
   ```toml
   [build-system]
   requires = ["setuptools>=61.0", "wheel"]
   build-backend = "setuptools.build_meta"
   ```

2. **[project] table with ALL required metadata** (PEP 621)
   ```toml
   [project]
   name = "your-package-name"
   version = "0.1.0"
   description = "Brief package description"
   authors = [{name = "Your Name", email = "you@example.com"}]
   dependencies = [
       "requests>=2.28.0",
       "click>=8.0.0",
   ]
   ```

3. **Proper license declaration** (PEP 639)
   ```toml
   [project]
   license = {text = "MIT"}
   # OR for SPDX expressions:
   # license = {text = "MIT OR Apache-2.0"}
   ```

4. **Version specifications following PEP 440**
   - Use semantic versioning: `MAJOR.MINOR.PATCH`
   - Specify dependency versions: `"package>=1.0.0,<2.0.0"`

5. **Dependency specifications following PEP 508**
   ```toml
   dependencies = [
       "requests>=2.28.0",
       "click>=8.0.0; python_version>='3.8'",
       "typing-extensions>=4.0.0; python_version<'3.10'",
   ]
   ```

6. **Support editable installs** (PEP 660)
   - Ensure `pip install -e .` works correctly
   - Test editable installs in development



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
