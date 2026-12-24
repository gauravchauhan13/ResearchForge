import Session from './Session'
import './style.css'
export const metadata = {title:'ResearchForge | Projects'}
export default function Layout({children}) {
  return <html lang="en"><body><Session>{children}</Session></body></html>
}
