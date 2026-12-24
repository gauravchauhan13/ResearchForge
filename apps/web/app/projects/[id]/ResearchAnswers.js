import {useEffect, useState} from 'react'

const labels={
  answered:'Answered',
  insufficient_evidence:'Insufficient evidence',
  retrieval_error:'Retrieval failed',
  provider_error:'Provider error'
}

export default function ResearchAnswers({projectId}){
  const url=`/api/projects/${projectId}/research/answers`
  const [history,setHistory]=useState(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')

  useEffect(()=>{
    const controller=new AbortController()
    fetch(url,{signal:controller.signal}).then(response=>{
      if(!response.ok) throw Error()
      return response.json()
    }).then(setHistory).catch(()=>{
      if(!controller.signal.aborted) setError('Could not load saved answers. Reload to try again.')
    })
    return ()=>controller.abort()
  },[url])

  async function ask(event){
    event.preventDefault()
    const form=event.currentTarget
    const question=new FormData(form).get('question').trim()
    if(!question) return setError('Enter a question.')
    setError('')
    setBusy(true)
    try {
      const response=await fetch(url,{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question})
      })
      if(response.status===422) return setError('Enter a question with at least one word or number.')
      if(!response.ok) throw Error()
      const result=await response.json()
      setHistory(previous=>[result,...previous])
      if(result.status==='answered') form.reset()
    } catch {
      setError('Could not confirm the answer. Reload to check saved answers.')
    } finally {setBusy(false)}
  }

  return <form className="answers" onSubmit={ask}>
    <h2>Ask your PDFs</h2>
    <label>Question
      <textarea name="question" rows={2} maxLength={200} required readOnly={busy}
        placeholder="What latency did the study report?"/>
    </label>
    <p>The configured model receives your question and passages from this project. Check the quoted evidence against the PDF.</p>
    <button disabled={!history||busy}>{busy?'Checking project pages…':'Ask question'}</button>
    {error && <p role="alert">{error}</p>}
    <div aria-live="polite">
      {!history && !error && <p>Loading saved answers…</p>}
    {history?.length===0 && <p className="hint">No saved answers yet. Ask a question about an uploaded paper.</p>}
      {history?.map(item=>
        <div className="answer" key={item.id}>
          <small>{labels[item.status]}</small>
          <h3>{item.question}</h3>
          <p>{item.answer}</p>
          {item.citations.map((citation,index)=>
            <div key={index}>[{index+1}] {citation.source_label}</div>
          )}
        </div>
      )}
    </div>
  </form>
}
