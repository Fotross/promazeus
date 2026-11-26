FROM golang:1.23 AS build
WORKDIR /src
COPY go.mod go.sum* ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -o /out/promazeus ./cmd/promazeus
RUN CGO_ENABLED=0 go build -o /out/demo-metrics ./cmd/demo-metrics

FROM scratch
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /out/promazeus /promazeus
COPY --from=build /out/demo-metrics /demo-metrics
USER 65532:65532
EXPOSE 8080
ENTRYPOINT ["/promazeus"]
