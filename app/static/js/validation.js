// Browser checks give quick feedback; Flask repeats the checks before saving.
document.querySelectorAll('form[method="POST"]').forEach(function (form) {
  function field(name) { return form.elements.namedItem(name); }
  function error(input, message) { if (input) input.setCustomValidity(message); }

  function validate() {
    form.querySelectorAll('input, select, textarea').forEach(function (input) {
      input.setCustomValidity('');
      if (input.required && input.type !== 'password' && !input.value.trim()) {
        error(input, 'Please fill out this field.');
      }
    });
    const password = field('password');
    const confirm = field('confirm_password');
    if (confirm && password && confirm.value !== password.value) {
      error(confirm, 'Passwords do not match.');
    }
    const maxMarks = field('max_marks');
    if (maxMarks && maxMarks.value && Number(maxMarks.value) <= 0) {
      error(maxMarks, 'Maximum marks must be greater than zero.');
    }

    [['slot_creation_start', 'slot_creation_end'], ['booking_start', 'booking_end']].forEach(function (names) {
      const start = field(names[0]);
      const end = field(names[1]);
      if (!start || !end) return;
      if (Boolean(start.value) !== Boolean(end.value)) {
        error(start.value ? end : start, 'Provide both the start and end of this period.');
      } else if (start.value && start.value >= end.value) {
        error(end, 'The end must be after the start.');
      }
    });
    const creationEnd = field('slot_creation_end');
    const bookingStart = field('booking_start');
    if (creationEnd && bookingStart && creationEnd.value && bookingStart.value && creationEnd.value > bookingStart.value) {
      error(bookingStart, 'Booking must start after slot creation ends.');
    }

    const date = field('date');
    const startTime = field('start_time');
    const endTime = field('end_time');
    if (date && startTime && endTime && date.value && startTime.value && endTime.value) {
      const start = new Date(date.value + 'T' + startTime.value + ':00Z');
      const end = new Date(date.value + 'T' + endTime.value + ':00Z');
      if (start <= new Date()) error(date, 'Choose a future slot in UTC.');
      if (end <= start) error(endTime, 'The end time must be after the start time.');
      const examination = field('examination_id');
      const option = examination && examination.selectedOptions[0];
      if (option) {
        if ((end - start) / 60000 < Number(option.dataset.duration)) {
          error(endTime, 'The slot must be at least as long as the examination.');
        }
        if (option.dataset.bookingEnd && start <= new Date(option.dataset.bookingEnd + 'Z')) {
          error(date, 'The slot must start after student booking closes.');
        }
      }
    }
  }
  form.addEventListener('input', validate);
  form.addEventListener('change', validate);
  form.addEventListener('submit', function (event) {
    validate();
    if (!form.reportValidity()) event.preventDefault();
  });
  validate();
});
