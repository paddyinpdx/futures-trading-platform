# Keryx Architecture Diagrams

This directory contains architecture and process flow diagrams for the Keryx trading system.

## Signal Qualification Sequence Diagram

**File:** `signal-qualification-sequence.puml`

A detailed PlantUML sequence diagram showing the complete signal qualification pipeline from TradingView webhook to trade execution or rejection.

### What it shows:

1. **Signal Reception**: Webhook from TradingView → parsing → TradeManager
2. **Pre-Qualification Data Gathering**: Fetching levels, FVG zones, market conditions from database
3. **7-Stage Qualification Pipeline**:
   - Stage 1: Directional Bias (price vs VWAP/POC/Settlement)
   - Stage 2: Support/Resistance Proximity (distance-based adjustments)
   - Stage 3: Confluence Scoring (multiple levels nearby = stronger zone)
   - Stage 3.5: Market Conditions (blockers + boosters)
   - Stage 4: FVG Zone Check (fair value gap alignment)
   - Stage 5: Time-Based Adjustments (power hour, doldrums, etc.)
   - Stage 6: Custom Rules (user-configurable conditions)
   - Stage 7: Final Gating (hard rejections)
4. **Flowchart Trace Building**: Every decision tracked in real-time for visualization
5. **Trade Execution/Storage**: Final result stored with complete audit trail

### How to view:

#### Option 1: Online PlantUML Editor
1. Go to https://www.plantuml.com/plantuml/uml/
2. Copy/paste the contents of `signal-qualification-sequence.puml`
3. View the rendered diagram

#### Option 2: VS Code Extension
1. Install the "PlantUML" extension in VS Code
2. Open `signal-qualification-sequence.puml`
3. Press `Alt+D` (or `Option+D` on Mac) to preview

#### Option 3: Command Line (requires PlantUML)
```bash
# Install PlantUML (requires Java)
brew install plantuml

# Generate PNG
plantuml signal-qualification-sequence.puml

# Generate SVG (better for zooming)
plantuml -tsvg signal-qualification-sequence.puml
```

## Comparison: Static vs Dynamic Flowcharts

### Static Sequence Diagram (this file)
- **Purpose**: Understanding the overall architecture and flow
- **Audience**: Developers, system designers
- **Shows**: All possible paths, interactions between components, method calls
- **Use case**: Learning the system, debugging, architectural changes

### Dynamic Flowcharts (per-signal)
- **Purpose**: Understanding why a specific signal was accepted/rejected
- **Audience**: Traders, analysts, debugging specific trade decisions
- **Shows**: The exact path this specific signal took, with actual values
- **Use case**: "Why didn't this signal trade?", "Why was confidence adjusted from 60 to 45?"
- **Access**: `/confidences/{id}/flowchart` API endpoint, viewable in web UI

Both are complementary - the sequence diagram shows the "what can happen", while the per-signal flowcharts show "what actually happened".
