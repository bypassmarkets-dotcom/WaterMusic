module.exports = {
  apps: [
    {
      name: 'sing-together',
      script: 'python3',
      args: 'server.py',
      cwd: '/home/user/webapp',
      env: {
        WATERMUSIC_HOST: '0.0.0.0',
        WATERMUSIC_PORT: '3000',
        WATERMUSIC_PUBLIC_URL: (process.env.WATERMUSIC_PUBLIC_URL || 'http://localhost:3000'),
      },
      watch: false, instances: 1, exec_mode: 'fork',
    },
  ],
};
