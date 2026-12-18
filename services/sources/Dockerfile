FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /src
COPY pom.xml ./
COPY src ./src
RUN mvn -B package dependency:copy-dependencies -DincludeScope=runtime

FROM eclipse-temurin:21-jre-noble AS java
FROM mcr.microsoft.com/playwright/python:v1.55.0-noble
COPY --from=java /opt/java/openjdk /opt/java/openjdk
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir playwright==1.55.0 "yt-dlp>=2025.10.14,<2028" "ddgs>=9,<10" "urllib3>=2.2,<3" jieba==0.42.1
COPY --from=build /src/target/classes ./classes
COPY --from=build /src/target/dependency ./lib
COPY bridge.py buyin.py buyin_catalog.py buyin_profile.py buyin_scope.py buyin_session.py buyin_browser.py buyin_settlement.py buyin_page_status.py buyin_setup_browser.py video_metadata.py web_search.py media_classifier.py publisher_links.py benchmark_candidates.py ./
RUN python3 -c "import bridge, buyin, buyin_session"
EXPOSE 8090
CMD ["/opt/java/openjdk/bin/java", "-Dsun.net.httpserver.maxReqTime=15", "-Dsun.net.httpserver.maxRspTime=250", "-XX:MaxRAMPercentage=60", "-cp", "classes:lib/*", "studio.research.SourceServer"]
