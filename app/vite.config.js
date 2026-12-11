import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';

export default {
  plugins: [react(), tailwindcss()],
  server: {
    port: 5174,
    strictPort: true,
    // 8502 rather than the usual 8000: other local projects already answer on
    // 8000 and 8020, and the proxy would quietly hand /api requests to them.
    // Override with OB_API_TARGET when the API runs somewhere else.
    proxy: { '/api': process.env.OB_API_TARGET ?? 'http://127.0.0.1:8502' },
  },
};
