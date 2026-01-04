"""
Flowchart Builder for Signal Qualification

Tracks each decision step during signal qualification and generates
a visual flowchart showing the complete decision-making process.
"""

from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any


@dataclass
class FlowchartNode:
    """Represents a single node in the qualification flowchart."""

    id: str
    type: str  # "start", "decision", "process", "end"
    label: str
    value: Optional[Any] = None
    children: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


class FlowchartBuilder:
    """
    Builds a flowchart representation of signal qualification process.

    Usage:
        builder = FlowchartBuilder(signal_direction="bullish", original_confidence=75)
        builder.add_start()
        builder.add_decision("bias_check", "Directional Bias", aligned=True, bias="bullish", adjustment=+10)
        ...
        trace = builder.build()
    """

    def __init__(self, signal_direction: str, original_confidence: int):
        self.nodes: List[FlowchartNode] = []
        self.node_counter = 0
        self.signal_direction = signal_direction
        self.original_confidence = original_confidence
        self.current_confidence = original_confidence
        self.path: List[str] = []  # Track the execution path

    def _next_id(self) -> str:
        """Generate next node ID."""
        self.node_counter += 1
        return f"n{self.node_counter}"

    def add_start(self) -> str:
        """Add start node."""
        node_id = self._next_id()
        self.nodes.append(
            FlowchartNode(
                id=node_id,
                type="start",
                label=f"Signal: {self.signal_direction.upper()}\\nConfidence: {self.original_confidence}",
            )
        )
        self.path.append(node_id)
        return node_id

    def add_decision(
        self,
        stage: str,
        label: str,
        passed: bool,
        condition: str = None,
        value: Any = None,
        adjustment: int = 0,
    ) -> str:
        """
        Add a decision node.

        Args:
            stage: Stage identifier (e.g., "bias_check", "support_check")
            label: Display label
            passed: Whether the condition passed
            condition: Description of the condition checked
            value: The value being checked
            adjustment: Confidence adjustment applied
        """
        node_id = self._next_id()

        # Update confidence
        self.current_confidence += adjustment

        # Build label
        decision_label = label
        if condition:
            decision_label += f"\\n{condition}"
        if value is not None:
            decision_label += f"\\nValue: {value}"
        if adjustment != 0:
            decision_label += f"\\nAdjustment: {adjustment:+d}"
            decision_label += f"\\nConfidence: {self.current_confidence}"

        self.nodes.append(
            FlowchartNode(
                id=node_id,
                type="decision",
                label=decision_label,
                value=passed,
                metadata={
                    "stage": stage,
                    "passed": passed,
                    "adjustment": adjustment,
                    "confidence_after": self.current_confidence,
                },
            )
        )
        self.path.append(node_id)
        return node_id

    def add_process(self, stage: str, label: str, details: str = None, adjustment: int = 0) -> str:
        """
        Add a process node (calculation, data retrieval, etc).

        Args:
            stage: Stage identifier
            label: Display label
            details: Additional details
            adjustment: Confidence adjustment
        """
        node_id = self._next_id()

        # Update confidence
        self.current_confidence += adjustment

        # Build label
        process_label = label
        if details:
            process_label += f"\\n{details}"
        if adjustment != 0:
            process_label += f"\\nAdjustment: {adjustment:+d}"
            process_label += f"\\nConfidence: {self.current_confidence}"

        self.nodes.append(
            FlowchartNode(
                id=node_id,
                type="process",
                label=process_label,
                metadata={
                    "stage": stage,
                    "adjustment": adjustment,
                    "confidence_after": self.current_confidence,
                },
            )
        )
        self.path.append(node_id)
        return node_id

    def add_blocker(self, stage: str, reason: str, details: str = None) -> str:
        """
        Add a blocker node (immediate rejection).

        Args:
            stage: Stage identifier
            reason: Block reason
            details: Additional details
        """
        node_id = self._next_id()

        blocker_label = f"BLOCKED: {reason}"
        if details:
            blocker_label += f"\\n{details}"
        blocker_label += f"\\nFinal Confidence: {self.current_confidence}"

        self.nodes.append(
            FlowchartNode(
                id=node_id,
                type="blocker",
                label=blocker_label,
                metadata={
                    "stage": stage,
                    "reason": reason,
                    "final_confidence": self.current_confidence,
                },
            )
        )
        self.path.append(node_id)
        return node_id

    def add_end(self, action: str, final_confidence: int) -> str:
        """
        Add end node.

        Args:
            action: "trade" or "skip"
            final_confidence: Final confidence score
        """
        node_id = self._next_id()

        self.current_confidence = final_confidence

        end_label = f"Result: {action.upper()}"
        end_label += f"\\nFinal Confidence: {final_confidence}"
        end_label += f"\\nChange: {final_confidence - self.original_confidence:+d}"

        self.nodes.append(
            FlowchartNode(
                id=node_id,
                type="end",
                label=end_label,
                metadata={
                    "action": action,
                    "final_confidence": final_confidence,
                    "total_adjustment": final_confidence - self.original_confidence,
                },
            )
        )
        self.path.append(node_id)
        return node_id

    def build(self) -> dict:
        """
        Build the complete flowchart trace.

        Returns:
            Dict with nodes, path, and metadata
        """
        return {
            "nodes": [
                {
                    "id": node.id,
                    "type": node.type,
                    "label": node.label,
                    "value": node.value,
                    "children": node.children,
                    "metadata": node.metadata,
                }
                for node in self.nodes
            ],
            "path": self.path,
            "metadata": {
                "signal_direction": self.signal_direction,
                "original_confidence": self.original_confidence,
                "final_confidence": self.current_confidence,
                "total_adjustment": self.current_confidence - self.original_confidence,
            },
        }

    def to_mermaid(self) -> str:
        """
        Generate Mermaid flowchart syntax.

        Returns:
            Mermaid flowchart markup
        """
        lines = ["flowchart TD"]

        # Add node definitions
        for node in self.nodes:
            # Choose node shape based on type
            if node.type == "start":
                shape = f"([{node.label}])"
            elif node.type == "end":
                shape = f"([{node.label}])"
            elif node.type == "decision":
                shape = f"{{{{{node.label}}}}}"
            elif node.type == "blocker":
                shape = f"[/{node.label}/]"
            else:  # process
                shape = f"[{node.label}]"

            lines.append(f"    {node.id}{shape}")

        # Add edges (connections between nodes)
        for i in range(len(self.path) - 1):
            current_id = self.path[i]
            next_id = self.path[i + 1]
            lines.append(f"    {current_id} --> {next_id}")

        # Add styling based on adjustment (upgrade/downgrade/neutral)
        lines.append("")
        lines.append(
            "    classDef startBullish fill:#fff,stroke:#4caf50,stroke-width:3px,color:#4caf50"
        )
        lines.append(
            "    classDef startBearish fill:#fff,stroke:#e53935,stroke-width:3px,color:#e53935"
        )
        lines.append(
            "    classDef endUpgrade fill:#c8e6c9,stroke:#4caf50,stroke-width:3px,color:#000"
        )
        lines.append(
            "    classDef endDowngrade fill:#ffcdd2,stroke:#e53935,stroke-width:3px,color:#000"
        )
        lines.append("    classDef endNeutral fill:#fff,stroke:#666,stroke-width:3px,color:#000")
        lines.append("    classDef upgrade fill:#c8e6c9,stroke:#4caf50,stroke-width:2px,color:#000")
        lines.append(
            "    classDef downgrade fill:#ffcdd2,stroke:#e53935,stroke-width:2px,color:#000"
        )
        lines.append("    classDef neutral fill:#bbdefb,stroke:#1976d2,stroke-width:2px,color:#000")
        lines.append("    classDef blocker fill:#ffebee,stroke:#f44336,stroke-width:3px,color:#000")

        # Apply classes based on node type and adjustment
        for node in self.nodes:
            if node.type == "start":
                # Color start node based on signal direction
                if self.signal_direction.lower() == "bullish":
                    lines.append(f"    class {node.id} startBullish")
                else:
                    lines.append(f"    class {node.id} startBearish")
            elif node.type == "end":
                # Color end node based on total adjustment
                total_adj = self.current_confidence - self.original_confidence
                if total_adj > 0:
                    lines.append(f"    class {node.id} endUpgrade")
                elif total_adj < 0:
                    lines.append(f"    class {node.id} endDowngrade")
                else:
                    lines.append(f"    class {node.id} endNeutral")
            elif node.type == "blocker":
                lines.append(f"    class {node.id} blocker")
            else:
                # Color by adjustment: green for upgrade, red for downgrade, blue for neutral
                adjustment = node.metadata.get("adjustment", 0)
                if adjustment > 0:
                    lines.append(f"    class {node.id} upgrade")
                elif adjustment < 0:
                    lines.append(f"    class {node.id} downgrade")
                else:
                    lines.append(f"    class {node.id} neutral")

        return "\n".join(lines)
