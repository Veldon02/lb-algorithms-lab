FROM alpine:3.20

RUN apk add --no-cache build-base git openssl-dev zlib-dev linux-headers

WORKDIR /src
RUN git clone https://github.com/giltene/wrk2.git . \
  && make

ENTRYPOINT ["/src/wrk"]
