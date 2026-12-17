FROM nginx:1.27-alpine
COPY default.conf /etc/nginx/conf.d/default.conf
# Traffic starts on "blue"; scripts/deploy.sh rewrites this file and reloads Nginx to switch colours.
RUN mkdir -p /etc/nginx/active \
 && echo 'set $upstream http://helpdesk-blue:8000;' > /etc/nginx/active/color.conf
