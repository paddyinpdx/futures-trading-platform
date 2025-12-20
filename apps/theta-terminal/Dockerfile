# Theta Terminal - ThetaData HTTP API Server
# Runs locally to provide historical options data via HTTP API

FROM openjdk:21-slim

# Install wget for downloading the terminal JAR
RUN apt-get update && \
    apt-get install -y wget && \
    rm -rf /var/lib/apt/lists/*

# Create directory for Theta Terminal
WORKDIR /app

# Download the latest stable Theta Terminal JAR
RUN wget -O ThetaTerminal.jar https://download-stable.thetadata.us/

# Expose HTTP API port
EXPOSE 25510

# Health check - verify terminal is running and responsive
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD wget --spider -q http://localhost:25510/v2/system/status || exit 1

# Run Theta Terminal with credentials from environment variables
# Username and password are passed as command-line arguments
CMD java -jar ThetaTerminal.jar ${THETADATA_USERNAME} ${THETADATA_PASSWORD}
