FROM nginx:alpine

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html /usr/share/nginx/html/index.html

# COPY keeps the host file's mode. If index.html happens to be 600 on the host,
# the nginx worker cannot read it and every request returns 403 Forbidden rather
# than the page. Force readable permissions so the image never depends on that.
RUN chmod 755 /usr/share/nginx/html \
 && chmod 644 /usr/share/nginx/html/index.html /etc/nginx/conf.d/default.conf

EXPOSE 80
