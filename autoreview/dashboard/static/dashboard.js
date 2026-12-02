(function () {
  var statsUrl = window.AUTOREVIEW_STATS_URL;
  if (!statsUrl || typeof window.Chart === "undefined") {
    return;
  }

  var dailyChart = null;
  var categoryChart = null;
  var cachedPayload = null;

  function themePalette() {
    var styles = getComputedStyle(document.documentElement);
    return {
      text: styles.getPropertyValue("--text").trim() || "#0f172a",
      muted: styles.getPropertyValue("--text-muted").trim() || "#475569",
      border: styles.getPropertyValue("--border").trim() || "#e2e8f0",
      surface: styles.getPropertyValue("--surface").trim() || "#ffffff"
    };
  }

  function renderCharts(payload) {
    if (!payload) return;
    var palette = themePalette();

    var dailyCanvas = document.getElementById("findingsPerDayChart");
    if (dailyCanvas && payload.findings_per_day) {
      if (dailyChart) {
        dailyChart.destroy();
      }
      var series = payload.findings_per_day.series || {};
      dailyChart = new window.Chart(dailyCanvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: payload.findings_per_day.labels || [],
          datasets: [
            {
              label: "Critical",
              data: series.critical || [],
              backgroundColor: "#ef4444"
            },
            {
              label: "Major",
              data: series.major || [],
              backgroundColor: "#f97316"
            },
            {
              label: "Minor",
              data: series.minor || [],
              backgroundColor: "#eab308"
            },
            {
              label: "Info",
              data: series.info || [],
              backgroundColor: "#3b82f6"
            }
          ]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: {
            legend: {
              labels: { color: palette.text }
            }
          },
          scales: {
            x: {
              stacked: true,
              ticks: { color: palette.muted, maxRotation: 0, autoSkip: true },
              grid: { color: palette.border }
            },
            y: {
              stacked: true,
              beginAtZero: true,
              ticks: { color: palette.muted, precision: 0 },
              grid: { color: palette.border }
            }
          }
        }
      });
    }

    var catCanvas = document.getElementById("findingsByCategoryChart");
    if (
      catCanvas &&
      payload.findings_by_category &&
      (payload.findings_by_category.counts || []).length > 0
    ) {
      if (categoryChart) {
        categoryChart.destroy();
      }
      categoryChart = new window.Chart(catCanvas.getContext("2d"), {
        type: "doughnut",
        data: {
          labels: payload.findings_by_category.labels || [],
          datasets: [
            {
              data: payload.findings_by_category.counts || [],
              // Cool/neutral palette distinct from severity colors (red, orange, yellow, blue).
              backgroundColor: [
                "#14b8a6",
                "#8b5cf6",
                "#10b981",
                "#a855f7",
                "#64748b",
                "#0f766e",
                "#2dd4bf",
                "#c084fc",
                "#94a3b8"
              ],
              borderWidth: 2,
              borderColor: palette.surface
            }
          ]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: {
            legend: {
              position: "bottom",
              labels: {
                color: palette.text,
                padding: 14,
                boxWidth: 12,
                usePointStyle: true
              }
            }
          }
        }
      });
    }
  }

  fetch(statsUrl, { credentials: "same-origin" })
    .then(function (resp) {
      if (!resp.ok) throw new Error("Stats request failed: " + resp.status);
      return resp.json();
    })
    .then(function (data) {
      cachedPayload = data;
      renderCharts(cachedPayload);
    })
    .catch(function (err) {
      console.error("Failed to load AutoReview chart stats:", err);
    });

  window.addEventListener("autoreview:theme-change", function () {
    renderCharts(cachedPayload);
  });
})();
