(function () {
  "use strict";

  function getApiKey() {
    return localStorage.getItem("api_key") || "";
  }

  function preventDefaults(e) {
    e.preventDefault();
    e.stopPropagation();
  }

  function setupAuthForms() {
    document.querySelectorAll("form[data-needs-api-key]").forEach(function (form) {
      form.addEventListener("submit", function () {
        var input = form.querySelector('input[name="api_key"]');
        if (input) {
          input.value = getApiKey();
        }
      });
    });
  }

  function setupDragAndDrop(area, input, onFiles) {
    ["dragenter", "dragover", "dragleave", "drop"].forEach(function (eventName) {
      area.addEventListener(eventName, preventDefaults, false);
      document.body.addEventListener(eventName, preventDefaults, false);
    });

    ["dragenter", "dragover"].forEach(function (eventName) {
      area.addEventListener(eventName, function () {
        area.classList.add("is-dragover");
      }, false);
    });

    ["dragleave", "drop"].forEach(function (eventName) {
      area.addEventListener(eventName, function () {
        area.classList.remove("is-dragover");
      }, false);
    });

    area.addEventListener("drop", function (e) {
      var files = e.dataTransfer.files;
      if (!files || !files.length) {
        return;
      }
      input.files = files;
      onFiles();
    }, false);
  }

  function showUploadSelection() {
    var input = document.getElementById("fileInput");
    var nameDiv = document.getElementById("fileName");
    var btn = document.getElementById("uploadBtn");
    if (!input || !nameDiv || !btn) {
      return;
    }

    if (input.files.length > 0) {
      nameDiv.textContent =
        input.files.length === 1
          ? "Selected: " + input.files[0].name
          : "Selected: " + input.files.length + " files";
      btn.classList.remove("is-hidden");
    }
  }

  function showMergeSelection() {
    var input = document.getElementById("mergeInput");
    var nameDiv = document.getElementById("mergeFileName");
    var btn = document.getElementById("mergeBtn");
    if (!input || !nameDiv || !btn) {
      return;
    }

    if (input.files.length > 0) {
      nameDiv.textContent = "Selected: " + input.files.length + " files";
      btn.classList.remove("is-hidden");
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    setupAuthForms();

    var uploadForm = document.getElementById("uploadForm");
    var fileInput = document.getElementById("fileInput");
    var mergeForm = document.getElementById("mergeForm");
    var mergeInput = document.getElementById("mergeInput");

    if (uploadForm && fileInput) {
      setupDragAndDrop(uploadForm, fileInput, showUploadSelection);
      fileInput.addEventListener("change", showUploadSelection);
    }

    if (mergeForm && mergeInput) {
      setupDragAndDrop(mergeForm, mergeInput, showMergeSelection);
      mergeInput.addEventListener("change", showMergeSelection);
    }
  });
})();
