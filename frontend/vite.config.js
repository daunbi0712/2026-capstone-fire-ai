import fs from 'node:fs';
import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';

// `npm run dev:mobile` serves over HTTPS so phones on the same Wi-Fi can use the camera
// (browsers only allow getUserMedia on https:// or localhost). Self-signed cert in ./certs.
export default defineConfig(({mode}) => {
  const https = mode === 'mobile' && fs.existsSync('certs/key.pem')
    ? {key: fs.readFileSync('certs/key.pem'), cert: fs.readFileSync('certs/cert.pem')}
    : undefined;
  return {
    plugins: [react()],
    server: {
      https,
      proxy: {
        '/api': 'http://127.0.0.1:8000',
        '/ws': {target: 'ws://127.0.0.1:8000', ws: true},
      },
    },
  };
});
