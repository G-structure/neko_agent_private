package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"os/signal"
	"sync"
	"syscall"
	"time"

	"github.com/gorilla/websocket"
	"github.com/rs/zerolog"
	"github.com/rs/zerolog/log"
)

type Message struct {
	Event   string      `json:"event"`
	Payload interface{} `json:"payload,omitempty"`
}

type HeartbeatPayload struct{}

type WSClient struct {
	url                string
	conn               *websocket.Conn
	mu                 sync.RWMutex
	heartbeatInterval  time.Duration
	lastHeartbeatSent  time.Time
	lastHeartbeatRecv  time.Time
	incomingChan       chan []byte  // Messages from server to Python agent
	outgoingChan       chan []byte  // Messages from Python agent to server
	heartbeatStopChan  chan struct{}
	reconnectStopChan  chan struct{}
	shutdown           chan struct{}
	isConnected        bool
}

func NewWSClient(url string) *WSClient {
	return &WSClient{
		url:               url,
		heartbeatInterval: 5 * time.Second, // Send heartbeat every 5 seconds (faster than 10s server requirement)
		incomingChan:      make(chan []byte, 1000),
		outgoingChan:      make(chan []byte, 1000),
		heartbeatStopChan: make(chan struct{}),
		reconnectStopChan: make(chan struct{}),
		shutdown:          make(chan struct{}),
	}
}

func (c *WSClient) Connect(ctx context.Context) error {
	headers := http.Header{}
	headers.Set("User-Agent", "Neko-Agent-WS-Client/1.0")

	log.Info().Str("url", c.url).Msg("Connecting to websocket")
	
	dialer := websocket.Dialer{
		HandshakeTimeout: 30 * time.Second,
		ReadBufferSize:   4096,
		WriteBufferSize:  4096,
	}

	conn, _, err := dialer.Dial(c.url, headers)
	if err != nil {
		return fmt.Errorf("failed to dial websocket: %w", err)
	}

	c.mu.Lock()
	c.conn = conn
	c.isConnected = true
	c.lastHeartbeatRecv = time.Now()
	c.mu.Unlock()

	log.Info().Msg("Successfully connected to websocket")
	return nil
}

func (c *WSClient) startHeartbeat(ctx context.Context) {
	ticker := time.NewTicker(c.heartbeatInterval)
	defer ticker.Stop()

	log.Info().Dur("interval", c.heartbeatInterval).Msg("Starting automatic heartbeat")

	for {
		select {
		case <-ticker.C:
			c.mu.Lock()
			if c.conn != nil && c.isConnected {
				// Send immediate heartbeat without queuing
				heartbeatMsg := Message{
					Event:   "client/heartbeat",
					Payload: HeartbeatPayload{},
				}
				
				data, err := json.Marshal(heartbeatMsg)
				if err != nil {
					log.Error().Err(err).Msg("Failed to marshal heartbeat")
					c.mu.Unlock()
					continue
				}

				// Set write deadline to prevent blocking
				c.conn.SetWriteDeadline(time.Now().Add(5 * time.Second))
				err = c.conn.WriteMessage(websocket.TextMessage, data)
				if err != nil {
					log.Error().Err(err).Msg("Failed to send heartbeat")
					c.isConnected = false
					c.mu.Unlock()
					return
				}
				
				c.lastHeartbeatSent = time.Now()
				log.Debug().Time("sent_at", c.lastHeartbeatSent).Msg("Heartbeat sent")
			}
			c.mu.Unlock()

		case <-c.heartbeatStopChan:
			log.Info().Msg("Heartbeat stopped")
			return
		case <-ctx.Done():
			log.Info().Msg("Heartbeat stopped due to context cancellation")
			return
		}
	}
}

func (c *WSClient) readMessages(ctx context.Context) {
	defer func() {
		c.mu.Lock()
		c.isConnected = false
		c.mu.Unlock()
	}()

	for {
		select {
		case <-ctx.Done():
			return
		default:
		}

		c.mu.RLock()
		conn := c.conn
		c.mu.RUnlock()
		
		if conn == nil {
			return
		}

		// Set read deadline to detect connection issues
		conn.SetReadDeadline(time.Now().Add(60 * time.Second))
		
		messageType, data, err := conn.ReadMessage()
		if err != nil {
			if websocket.IsUnexpectedCloseError(err, websocket.CloseGoingAway, websocket.CloseAbnormalClosure) {
				log.Error().Err(err).Msg("Websocket read error")
			}
			return
		}

		if messageType != websocket.TextMessage {
			continue
		}

		// Parse message to handle heartbeats automatically
		var msg Message
		if err := json.Unmarshal(data, &msg); err != nil {
			log.Warn().Err(err).Str("data", string(data)).Msg("Failed to parse message")
			// Forward unparseable messages to Python agent
			select {
			case c.incomingChan <- data:
			case <-ctx.Done():
				return
			default:
				log.Warn().Msg("Incoming message buffer full, dropping message")
			}
			continue
		}

		// Handle server heartbeat automatically
		if msg.Event == "system/heartbeat" {
			c.mu.Lock()
			c.lastHeartbeatRecv = time.Now()
			c.mu.Unlock()
			
			// Respond immediately to server heartbeat
			response := Message{
				Event:   "client/heartbeat",
				Payload: HeartbeatPayload{},
			}
			
			responseData, err := json.Marshal(response)
			if err != nil {
				log.Error().Err(err).Msg("Failed to marshal heartbeat response")
			} else {
				conn.SetWriteDeadline(time.Now().Add(5 * time.Second))
				if err := conn.WriteMessage(websocket.TextMessage, responseData); err != nil {
					log.Error().Err(err).Msg("Failed to send heartbeat response")
					return
				}
				log.Debug().Time("responded_at", time.Now()).Msg("Responded to server heartbeat")
			}
			
			// Don't forward heartbeat messages to Python agent
			continue
		}

		// Forward all other messages to Python agent
		select {
		case c.incomingChan <- data:
		case <-ctx.Done():
			return
		default:
			log.Warn().Msg("Incoming message buffer full, dropping message")
		}
	}
}

func (c *WSClient) writeMessages(ctx context.Context) {
	for {
		select {
		case data := <-c.outgoingChan:
			c.mu.RLock()
			conn := c.conn
			isConnected := c.isConnected
			c.mu.RUnlock()
			
			if !isConnected || conn == nil {
				log.Warn().Msg("Cannot send message: not connected")
				continue
			}

			// Filter out client heartbeat messages from Python agent to avoid duplicates
			var msg Message
			if err := json.Unmarshal(data, &msg); err == nil {
				if msg.Event == "client/heartbeat" {
					log.Debug().Msg("Filtered duplicate heartbeat from Python agent")
					continue
				}
			}

			conn.SetWriteDeadline(time.Now().Add(10 * time.Second))
			if err := conn.WriteMessage(websocket.TextMessage, data); err != nil {
				log.Error().Err(err).Msg("Failed to write message")
				c.mu.Lock()
				c.isConnected = false
				c.mu.Unlock()
				return
			}
			
		case <-ctx.Done():
			return
		}
	}
}

func (c *WSClient) reconnectLoop(ctx context.Context) {
	backoff := 1 * time.Second
	maxBackoff := 30 * time.Second
	
	for {
		select {
		case <-c.reconnectStopChan:
			return
		case <-ctx.Done():
			return
		default:
		}

		c.mu.RLock()
		connected := c.isConnected
		c.mu.RUnlock()

		if connected {
			time.Sleep(5 * time.Second) // Check connection status every 5 seconds
			continue
		}

		log.Info().Dur("backoff", backoff).Msg("Attempting to reconnect")
		
		if err := c.Connect(ctx); err != nil {
			log.Error().Err(err).Dur("backoff", backoff).Msg("Reconnection failed, retrying")
			
			time.Sleep(backoff)
			backoff *= 2
			if backoff > maxBackoff {
				backoff = maxBackoff
			}
			continue
		}

		// Reset backoff on successful connection
		backoff = 1 * time.Second
		
		// Restart message handlers
		go c.readMessages(ctx)
		go c.writeMessages(ctx)
		go c.startHeartbeat(ctx)

		log.Info().Msg("Successfully reconnected")
	}
}

func (c *WSClient) Run(ctx context.Context) error {
	// Initial connection
	if err := c.Connect(ctx); err != nil {
		return fmt.Errorf("initial connection failed: %w", err)
	}

	// Start all goroutines
	go c.readMessages(ctx)
	go c.writeMessages(ctx)
	go c.startHeartbeat(ctx)
	go c.reconnectLoop(ctx)

	// Handle stdin/stdout communication with Python agent
	go c.handleStdio(ctx)

	// Wait for shutdown
	<-c.shutdown
	
	// Stop heartbeat
	close(c.heartbeatStopChan)
	close(c.reconnectStopChan)
	
	// Close connection
	c.mu.Lock()
	if c.conn != nil {
		c.conn.Close()
	}
	c.mu.Unlock()

	log.Info().Msg("WebSocket client shut down")
	return nil
}

func (c *WSClient) handleStdio(ctx context.Context) {
	// Read from stdin (messages from Python agent) in a separate goroutine
	go func() {
		decoder := json.NewDecoder(os.Stdin)
		for {
			select {
			case <-ctx.Done():
				return
			default:
			}
			
			var msg json.RawMessage
			if err := decoder.Decode(&msg); err != nil {
				if err.Error() == "EOF" {
					log.Info().Msg("Python agent disconnected (EOF)")
					close(c.shutdown)
					return
				}
				log.Error().Err(err).Msg("Failed to decode message from Python agent")
				continue
			}

			select {
			case c.outgoingChan <- msg:
			case <-ctx.Done():
				return
			default:
				log.Warn().Msg("Outgoing message buffer full, dropping message from Python agent")
			}
		}
	}()

	// Write to stdout (messages to Python agent)
	encoder := json.NewEncoder(os.Stdout)
	for {
		select {
		case data := <-c.incomingChan:
			if err := encoder.Encode(json.RawMessage(data)); err != nil {
				log.Error().Err(err).Msg("Failed to encode message to Python agent")
			}
		case <-ctx.Done():
			return
		}
	}
}

func (c *WSClient) Shutdown() {
	select {
	case <-c.shutdown:
		// Already shut down
	default:
		close(c.shutdown)
	}
}

func main() {
	// Configure logging
	zerolog.SetGlobalLevel(zerolog.InfoLevel)
	if os.Getenv("DEBUG") == "1" {
		zerolog.SetGlobalLevel(zerolog.DebugLevel)
	}

	// Pretty logging to stderr
	log.Logger = log.Output(zerolog.ConsoleWriter{Out: os.Stderr, TimeFormat: "15:04:05"})

	// Get WebSocket URL from command line or environment
	wsURL := os.Getenv("NEKO_WS")
	if len(os.Args) > 1 {
		wsURL = os.Args[1]
	}

	if wsURL == "" {
		log.Fatal().Msg("WebSocket URL required. Set NEKO_WS environment variable or pass as argument.")
	}

	// Create client
	client := NewWSClient(wsURL)

	// Setup signal handling
	ctx, cancel := context.WithCancel(context.Background())
	sigChan := make(chan os.Signal, 1)
	signal.Notify(sigChan, os.Interrupt, syscall.SIGTERM)

	go func() {
		<-sigChan
		log.Info().Msg("Received shutdown signal")
		cancel()
		client.Shutdown()
	}()

	// Run the client
	log.Info().Str("url", wsURL).Msg("Starting WebSocket client")
	if err := client.Run(ctx); err != nil {
		log.Fatal().Err(err).Msg("WebSocket client failed")
	}
}