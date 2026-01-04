# Keryx Architecture Diagrams

This directory contains C4 architecture diagrams for the Keryx trading system.

## Diagrams

| File | Description |
|------|-------------|
| `c4-context.puml` | System context - Keryx and external systems (TradingView, Schwab, ThetaData) |
| `c4-container.puml` | Container view - API, database, web app, and their interactions |
| `c4-component.puml` | Component view - Internal modules within the API container |

## Viewing Diagrams

### Online (easiest)
Paste `.puml` contents at https://www.plantuml.com/plantuml/uml/

### VS Code Extension
1. Install the "PlantUML" extension
2. Open any `.puml` file
3. Press `Option+D` to preview

### Command Line
```bash
# Install PlantUML (requires Java)
brew install plantuml

# Generate SVG
plantuml -tsvg diagrams/*.puml
```

## Dynamic Flowcharts

For per-signal qualification flowcharts (showing why a specific signal was accepted/rejected), use the `/confidences/{id}/flowchart` API endpoint.
