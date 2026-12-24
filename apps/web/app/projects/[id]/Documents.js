import {useEffect, useState} from 'react'
import ResearchSearch from './ResearchSearch'

export default function Documents({projectId}){
  const url=`/api/projects/${projectId}/documents`
  const [documents,setDocuments]=useState(null)
  const [error,setError]=useState('')
  const [uploading,setUploading]=useState(false)

  useEffect(()=>{
    const controller=new AbortController()
    fetch(url,{signal:controller.signal})
      .then(response=>{
        if(!response.ok) throw Error()
        return response.json()
      })
      .then(setDocuments)
      .catch(()=>{
        if(!controller.signal.aborted) setError('Cannot load documents. Check the API and reload.')
      })
    return ()=>controller.abort()
  },[url])

  async function upload(event){
    event.preventDefault()
    const form=event.currentTarget
    const body=new FormData(form)
    const file=body.get('file')
    if(!file.size) return setError('The uploaded file is empty.')
    if(file.size>8*1024*1024) return setError('The PDF exceeds the 8 MiB limit.')
    setUploading(true)
    setError('')
    try {
      const response=await fetch(url,{method:'POST',body})
      const result=await response.json()
      if(!response.ok){
        return setError(typeof result.detail==='string'?result.detail:'Choose one valid PDF.')
      }
      setDocuments(previous=>[result,...previous])
      form.reset()
    } catch {
      setError('Upload could not be confirmed. Reload to check your documents.')
    } finally {
      setUploading(false)
    }
  }

  return <>
  <form onSubmit={upload}>
    <h2>Research documents</h2>
    <label>Choose one PDF (up to 8 MiB)
      <input type="file" name="file" accept=".pdf,application/pdf" required disabled={uploading}/>
    </label>
    <button disabled={!documents||uploading}>{uploading?'Uploading and extracting text…':'Upload PDF'}</button>
    {error && <p role="alert">{error}</p>}
    <div aria-live="polite">
      {!documents && !error && <p>Loading documents…</p>}
      {documents?.length===0 && <p>Upload a paper with selectable text to search its pages and cite evidence.</p>}
      {documents?.map(doc=>
        <div className="document" key={doc.id}>
          <strong>{doc.filename}</strong>
          <span>{doc.page_count} {doc.page_count===1?'page':'pages'} · {doc.status==='ready'?'Uploaded · Text extracted':'Uploaded · No extractable text'}</span>
        </div>
      )}
    </div>
  </form>
  {documents?.length>0 && <ResearchSearch key={documents.length} projectId={projectId} documents={documents}/>}
  </>
}
