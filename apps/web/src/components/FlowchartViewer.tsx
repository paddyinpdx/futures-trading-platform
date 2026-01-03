import { useEffect, useRef, useState } from 'react'
import mermaid from 'mermaid'

interface FlowchartViewerProps {
  diagram: string
  className?: string
}

export function FlowchartViewer({ diagram, className = '' }: FlowchartViewerProps) {
  const mermaidRef = useRef<HTMLDivElement>(null)
  const [error, setError] = useState<string | null>(null)
  const [renderKey, setRenderKey] = useState(0)

  useEffect(() => {
    // Initialize mermaid with dark theme
    mermaid.initialize({
      startOnLoad: false,
      theme: 'dark',
      securityLevel: 'loose',
      flowchart: {
        useMaxWidth: true,
        htmlLabels: true,
        curve: 'basis',
        wrappingWidth: 250,
        padding: 25,
      },
    })
  }, [])

  useEffect(() => {
    const renderDiagram = async () => {
      if (!mermaidRef.current || !diagram) return

      try {
        setError(null)

        // Generate unique ID for this diagram
        const id = `mermaid-${Date.now()}-${renderKey}`

        // Render the diagram to SVG
        const { svg } = await mermaid.render(id, diagram)

        // Set the rendered SVG as content
        if (mermaidRef.current) {
          mermaidRef.current.innerHTML = svg
        }
      } catch (error) {
        console.error('Mermaid rendering error:', error)
        setError('Failed to render flowchart')
        // Show raw diagram for debugging
        if (mermaidRef.current) {
          mermaidRef.current.innerHTML = `<pre>${diagram}</pre>`
        }
      }
    }

    renderDiagram()
    setRenderKey(prev => prev + 1)
  }, [diagram])

  return (
    <div className={`mermaid-container ${className}`}>
      {error && (
        <div className="text-red-500 text-sm mb-2">{error}</div>
      )}
      <div ref={mermaidRef} className="mermaid-output" />
    </div>
  )
}
