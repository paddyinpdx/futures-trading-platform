# Keryx Architecture Diagrams

This directory contains C4 model architectural diagrams for the Keryx trading system.

## Diagrams

1. **c4-context.puml** - System Context diagram showing Keryx and external systems
2. **c4-container.puml** - Container diagram showing major components (web-ui, tts-service, postgres, etc.)
3. **c4-component.puml** - Component diagram showing internal structure of the TTS Service

## Viewing the Diagrams

### Online Viewers

1. **PlantUML Online Server**
   - Go to: http://www.plantuml.com/plantuml/uml/
   - Paste the diagram code
   - View rendered diagram

2. **PlantText**
   - Go to: https://www.planttext.com/
   - Paste the diagram code
   - Click "Refresh"

### Local Rendering

#### VS Code Extension
1. Install "PlantUML" extension by jebbs
2. Open any `.puml` file
3. Press `Alt+D` to preview

#### Command Line (requires PlantUML and Graphviz)
```bash
# Install PlantUML
brew install plantuml graphviz  # macOS
# or
sudo apt-get install plantuml graphviz  # Linux

# Generate PNG
plantuml c4-context.puml
plantuml c4-container.puml
plantuml c4-component.puml

# Generate SVG (scalable)
plantuml -tsvg c4-context.puml
plantuml -tsvg c4-container.puml
plantuml -tsvg c4-component.puml
```

#### Docker
```bash
docker run --rm -v $(pwd):/data plantuml/plantuml -tsvg /data/*.puml
```

### IntelliJ IDEA / PyCharm
1. Install "PlantUML Integration" plugin
2. Right-click `.puml` file → "Open PlantUML Diagram"

## C4 Model Levels

- **Level 1 (Context)**: System in its environment, external actors and systems
- **Level 2 (Container)**: High-level technology choices and communication patterns
- **Level 3 (Component)**: Internal structure of the TTS Service container
- **Level 4 (Code)**: Not included - code-level details visible in source

## Architecture Overview

### Context Level
Keryx integrates with:
- TradingView (signal source)
- Schwab API (quotes and execution)
- ThetaData API (historical data)
- Trader (human operator)

### Container Level
- **Web UI**: React dashboard for monitoring and manual trading
- **TTS Service**: Python/FastAPI backend with trading engine
- **PostgreSQL**: Persistent storage for all trading data
- **WebSocket Server**: Real-time push updates

### Component Level (TTS Service)
Key components:
- **Trade Manager**: Core trading logic
- **Signal Qualifier**: Market context analysis
- **Schwab Client**: API integration
- **Schedulers**: Background tasks (quotes, monitoring, positions)
- **REST API**: HTTP endpoints for UI
- **WebSocket Broadcaster**: Real-time updates

## Updating Diagrams

When the architecture changes, update the relevant `.puml` files and regenerate the images.

## Documentation

For more about the C4 model: https://c4model.com/
