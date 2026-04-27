function showSection(id, el) {
    document.querySelectorAll('.section-block').forEach(b => b.classList.remove('visible'));

    const target = document.getElementById('section-' + id);
    if (target) target.classList.add('visible');

    document.querySelectorAll('.sidebar a').forEach(a => a.classList.remove('active'));
    el.classList.add('active');

    const parentSection = el.closest('.nav-section');
    if (parentSection) {
        parentSection.classList.add('expanded');
        const header = parentSection.querySelector('.nav-section-header');
        if (header) header.classList.add('active');
    }

    document.getElementById('content-wrapper').scrollTop = 0;
}

function toggleSection(id, el) {
    const navSection = document.getElementById('nav-' + id);
    if (!navSection) return;

    navSection.classList.toggle('expanded');
}

function showWelcome() {
    document.querySelectorAll('.section-block').forEach(b => b.classList.remove('visible'));
    const welcome = document.getElementById('section-welcome');
    if (welcome) welcome.classList.add('visible');

    document.querySelectorAll('.sidebar a').forEach(a => a.classList.remove('active'));
    document.querySelectorAll('.nav-section-header').forEach(h => h.classList.remove('active'));

    document.getElementById('content-wrapper').scrollTop = 0;
}

function goToSection(sectionId) {
    const navSection = document.getElementById('nav-' + sectionId);
    if (!navSection) return;

    navSection.classList.add('expanded');

    const firstChild = navSection.querySelector('.nav-children a');
    if (firstChild) {
        const targetId = firstChild.getAttribute('data-target');
        showSection(targetId, firstChild);
    }
}
