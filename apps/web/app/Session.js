'use client'

import {useEffect,useState} from 'react'

export default function Session({children}){
  const [user,setUser]=useState(undefined)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)

  useEffect(()=>{
    const controller=new AbortController()
    async function refresh(){
      try {
        const response=await fetch('/api/auth/session',{cache:'no-store',signal:controller.signal})
        if(response.status===401) return setUser(null)
        if(!response.ok) throw Error()
        setUser((await response.json()).username)
      } catch {
        if(!controller.signal.aborted){
          setUser(null)
          setError('Cannot reach ResearchForge. Check the connection and retry.')
        }
      }
    }
    refresh()
    window.addEventListener('pageshow',refresh)
    window.addEventListener('focus',refresh)
    return ()=>{
      controller.abort()
      window.removeEventListener('pageshow',refresh)
      window.removeEventListener('focus',refresh)
    }
  },[])

  async function change(event){
    event.preventDefault()
    setError('')
    setBusy(true)
    try {
      const response=await fetch(user?'/api/auth/logout':'/api/auth/login',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:user?undefined:JSON.stringify(Object.fromEntries(new FormData(event.currentTarget)))
      })
      if(user && (response.ok || response.status===401)){
        window.location.replace('/')
        return
      }
      if(!response.ok){
        const data=await response.json()
        return setError(data.detail || 'Sign-in failed. Please try again.')
      }
      setUser((await response.json()).username)
    } catch {
      setError('Could not confirm your session. Reload and try again.')
    } finally {setBusy(false)}
  }

  if(user===undefined) return <main><p role="status">Checking session...</p></main>
  if(!user) return <main className="sign-in">
    <b>&#9672; ResearchForge</b>
    <form onSubmit={change}>
      <h1>Sign in</h1>
      <label>Username<input name="username" autoComplete="username" required maxLength={64}/></label>
      <label>Password<input name="password" type="password" autoComplete="current-password" required maxLength={256}/></label>
      {error && <p role="alert">{error}</p>}
      <button disabled={busy}>{busy?'Signing in...':'Sign in'}</button>
    </form>
  </main>
  return <>
    <div className="account">
      <span>{user}</span>
      <button disabled={busy} onClick={change}>Sign out</button>
      {error && <span role="alert">{error}</span>}
    </div>
    <div key={user}>{children}</div>
  </>
}
