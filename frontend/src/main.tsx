import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import App from './App';
import { installUserEventLogging } from './lib/userEvents';
import './index.css';

installUserEventLogging();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
