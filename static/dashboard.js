document.addEventListener("DOMContentLoaded", function () {
  const notificationButton = document.getElementById("notification-button");
  const notificationMenu = document.getElementById("notification-menu");

  if (notificationButton && notificationMenu) {
    notificationButton.addEventListener("click", function (event) {
      event.stopPropagation();
      const isOpen = !notificationMenu.hidden;
      notificationMenu.hidden = isOpen;
      notificationButton.setAttribute("aria-expanded", String(!isOpen));
    });
    document.addEventListener("click", function (event) {
      if (!notificationMenu.contains(event.target) && event.target !== notificationButton) {
        notificationMenu.hidden = true;
        notificationButton.setAttribute("aria-expanded", "false");
      }
    });
  }

  const panels = Array.from(document.querySelectorAll("[data-panel]"));
  const links = Array.from(document.querySelectorAll(".side-nav .nav-link"));

  if (!panels.length) return;

  function showPanel(panelId, updateHash) {
    const target = document.getElementById(panelId);
    if (!target || !target.matches("[data-panel]")) return;

    const panelName = target.dataset.panel;
    panels.forEach(function (panel) {
      panel.hidden = panel.dataset.panel !== panelName;
    });

    links.forEach(function (link) {
      link.classList.toggle("active", link.getAttribute("href") === "#" + panelId);
    });

    document.body.classList.remove("nav-open");
    if (updateHash) {
      history.replaceState(null, "", "#" + panelId);
    }
  }

  links.forEach(function (link) {
    link.addEventListener("click", function (event) {
      const panelId = link.getAttribute("href").slice(1);
      if (document.getElementById(panelId)) {
        event.preventDefault();
        showPanel(panelId, true);
      }
    });
  });

  const hashPanel = window.location.hash.slice(1);
  const validHash = panels.some(function (panel) {
    return panel.id === hashPanel;
  });
  showPanel(validHash ? hashPanel : "overview", false);
});
