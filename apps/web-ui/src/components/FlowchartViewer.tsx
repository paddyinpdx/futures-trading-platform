import { useEffect, useRef } from 'react'
import mermaid from 'mermaid'

interface FlowchartViewerProps {
  diagram: string
  className?: string
}

export function FlowchartViewer({ diagram, className = '' }: FlowchartViewerProps) {
  const mermaidRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    // Initialize mermaid with dark theme
    mermaid.initialize({
      startOnLoad: true,
      theme: 'dark',
      securityLevel: 'loose',
      flowchart: {
        useMaxWidth: true,
        htmlLabels: true,
        curve: 'basis',
      },
    })
  }, [])

  useEffect(() => {
    if (mermaidRef.current && diagram) {
      // Clear previous content
      mermaidRef.current.removeAttribute('data-processed')
      mermaidRef.current.innerHTML = diagram

      // Render new diagram
      mermaid.run({
        nodes: [mermaidRef.current],
      }).catch((error) => {
        console.error('Mermaid rendering error:', error)
        // If rendering fails, show the raw diagram for debugging
        mermaidRef.current!.innerHTML = `<pre>${diagram}</pre>`
      })
    }
  }, [diagram])

  return (
    <div className={`mermaid-container ${className}`}>
      <div ref={mermaidRef} className="mermaid">
        {diagram}
      </div>
    </div>
  )
}
