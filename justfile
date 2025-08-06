# Neko Agent Justfile

# Start the nix development shell
shell:
    nix develop

# Launch the agent with a default task
agent:
    NEKO_LOGFILE="/Users/luc/projects/neko_agent/tmp/neko1.log" python src/agent.py --task "search for pics of cats"
#    #!/usr/bin/env bash
#    cd "{{justfile_directory()}}"
#    nix develop --command bash -c 'NEKO_LOGFILE="/Users/luc/projects/neko_agent/tmp/neko1.log" python src/agent.py --task "search for pics of cats"'

# Launch the agent with a custom task
agent-task task:
    #!/usr/bin/env bash
    cd "{{justfile_directory()}}"
    nix develop --command bash -c 'NEKO_LOGFILE="/Users/luc/projects/neko_agent/tmp/neko1.log" python src/agent.py --task "{{task}}"'

# Force kill the agent script
kill-agent:
    #!/usr/bin/env bash
    pkill -f "python src/agent.py" || echo "No agent process found"

# Launch the manual control script
manual:
    #!/usr/bin/env bash
    cd "{{justfile_directory()}}"
    nix develop --command bash -c 'NEKO_LOGFILE="/Users/luc/projects/neko_agent/tmp/neko1.log" python src/manual.py'

# Force kill the manual control script
kill-manual:
    #!/usr/bin/env bash
    pkill -f "python src/manual.py" || echo "No manual control process found"

# Force kill both agent and manual control scripts
kill-all:
    #!/usr/bin/env bash
    pkill -f "python src/agent.py" || echo "No agent process found"
    pkill -f "python src/manual.py" || echo "No manual control process found"

# Launch default browser at NEKO_URL
browser:
    open "$NEKO_URL"

# Create necessary directories
setup:
    mkdir -p tmp/actions

# View the agent log
log:
    tail -f /Users/luc/projects/neko_agent/tmp/neko1.log

# Show running neko processes
ps:
    ps aux | grep -E "(src/agent.py|src/manual.py)" | grep -v grep

# Clean up temporary files
clean:
    rm -rf tmp/actions/*
    rm -f tmp/frame.png
    rm -f tmp/neko1.log
    rm -f tmp/*.tmp
