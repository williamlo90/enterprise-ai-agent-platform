import { useState } from 'react';
import type { ReactNode } from 'react';
import { Button } from './Button';
import { Modal } from './Modal';

interface AppShellProps {
  variant?: 'workspace' | 'access';
  labels: { skip: string; navigation: string; menu: string; closeMenu: string; publicScope: string; publicView: string };
  navigation: ReactNode; children: ReactNode; actions?: ReactNode; renderHomeLink?: (children: ReactNode, sidebar?: boolean) => ReactNode;
}
export function AppShell({ labels, navigation, children, actions, renderHomeLink, variant = 'workspace' }: AppShellProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  const closeMenu = () => setMenuOpen(false);
  const brandContent = <><svg className="brand-mark" viewBox="0 0 28 28" aria-hidden="true"><path d="M5 5h13v18H5zM10 9h13v14H10M8 10h6M8 14h6M13 18h7" /></svg>
    <span>Enterprise AI<span className="brand-subtitle">Agent Platform</span></span></>;
  return <div className={'app-shell'+(variant==='access'?' app-shell--access':'')}>
    <a className="skip-link" href="#main-content">{labels.skip}</a>
    <header className="app-header">
      {renderHomeLink ? renderHomeLink(brandContent) : <a className="brand" href="/" aria-label="Enterprise AI Agent Platform">{brandContent}</a>}
      {variant!=='access'&&<span className="public-scope">{labels.publicView}</span>}
      {actions && <div className="session-controls">{actions}</div>}
      {variant!=='access'&&<Button className="mobile-menu-button" aria-haspopup="dialog" aria-expanded={menuOpen} onClick={() => setMenuOpen(true)}>{labels.menu}</Button>}
    </header>
    {variant!=='access'&&<aside className="sidebar">
      <div className="sidebar-brand">{renderHomeLink ? renderHomeLink(brandContent,true) : <a className="brand" href="/">{brandContent}</a>}</div><p className="scope-label">{labels.publicScope}</p>
      <nav aria-label={labels.navigation}>{navigation}</nav>
      <p className="sidebar-footnote">Enterprise AI Agent Platform</p>
    </aside>}
    <main id="main-content" tabIndex={-1} className="main-content">{children}</main>
    <Modal open={menuOpen} title={labels.navigation} closeLabel={labels.closeMenu} onClose={closeMenu}>
      <p className="modal-workspace">{labels.publicScope}</p><nav aria-label={labels.navigation} onClick={(event) => { if ((event.target as HTMLElement).closest('a')) closeMenu(); }}>{navigation}</nav>{actions&&<div className="mobile-session-controls">{actions}</div>}
    </Modal>
  </div>;
}
