import {useState} from 'react'

export default function ResearchSearch({projectId,documents}){
  const [results,setResults]=useState(null)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const searchable=documents.some(doc=>doc.status==='ready')

  async function search(event){
    event.preventDefault()
    const q=new FormData(event.currentTarget).get('q').trim()
    setResults(null)
    setError('')
    if(!q) return setError('Enter a word or number to search.')
    setBusy(true)
    try {
      const response=await fetch(`/api/projects/${projectId}/research/search?${new URLSearchParams({q})}`)
      if(response.status===404) return setError('Project not found. Return to Projects and choose another project.')
      if(response.status===422) return setError('Enter a word or number to search.')
      if(!response.ok) throw Error()
      setResults(await response.json())
    } catch {
      setError('Search failed. Check the API and try again.')
    } finally {
      setBusy(false)
    }
  }

  return <form role="search" onSubmit={search}>
    <h2>Search research</h2>
    {searchable ? <>
      <label htmlFor="research-query">Find pages containing any of these words</label>
      <div className="search-bar">
        <input id="research-query" name="q" type="search" required maxLength={200}
          readOnly={busy} onChange={()=>{setResults(null);setError('')}}/>
        <button disabled={busy}>{busy?'Searching…':'Search'}</button>
      </div>
    </> : <p>{documents.length?'These PDFs have no extractable text. Upload a PDF with selectable text.':'Upload a PDF above to search its pages.'}</p>}
    {error && <p role="alert">{error}</p>}
    <div aria-live="polite">
      {results?.length===0 && <p>No matching pages. Try another keyword.</p>}
      {results?.length>0 && <ol className="search-results">
        {results.map(result=>
          <li key={`${result.document_id}-${result.page_number}`}>
            <strong>{result.source_label}</strong>
            <p>{result.excerpt}</p>
          </li>
        )}
      </ol>}
    </div>
  </form>
}
