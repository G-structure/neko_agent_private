.PHONY: build clean test run-agent-go help

# Default target
help:
	@echo "Available targets:"
	@echo "  build        - Build the Go WebSocket client"
	@echo "  clean        - Clean built binaries"
	@echo "  test         - Test the Go WebSocket client"
	@echo "  run-agent-go - Run the Python agent with Go WebSocket client"
	@echo "  help         - Show this help message"

# Build the Go WebSocket client
build:
	@echo "Building Go WebSocket client..."
	go mod tidy
	go build -o ws_client ws_client.go
	@echo "Build complete: ws_client"

# Clean built binaries
clean:
	@echo "Cleaning built binaries..."
	rm -f ws_client
	@echo "Clean complete"

# Test the Go WebSocket client (requires NEKO_WS environment variable)
test:
	@if [ -z "$(NEKO_WS)" ]; then \
		echo "Error: NEKO_WS environment variable is required for testing"; \
		echo "Example: make test NEKO_WS=wss://neko.example.com/api/ws?token=..."; \
		exit 1; \
	fi
	@echo "Testing Go WebSocket client with $(NEKO_WS)"
	./ws_client $(NEKO_WS) &
	@echo "WebSocket client started. Check logs for heartbeat activity. Press Ctrl+C to stop."

# Run the Python agent with Go WebSocket client
run-agent-go:
	@if [ ! -f ws_client ]; then \
		echo "Building Go WebSocket client first..."; \
		$(MAKE) build; \
	fi
	@echo "Starting Python agent with Go WebSocket proxy..."
	python3 src/agent_with_go_ws.py

# Initialize Go module (run once)
init:
	go mod init neko_agent_ws
	go mod tidy