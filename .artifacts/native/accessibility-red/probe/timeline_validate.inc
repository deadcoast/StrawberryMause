  void validate_batch(ViewIdentity id, const MausEventBatchV1 &batch,
                      const std::vector<MausVisibleEventV1> &events,
                      bool capture) const override {
    require(id == id_, L"Stale timeline view", MAUS_E_STALE);
    if (batch.flags & MAUS_BATCH_ABORT) {
      require((active_ || failed_) && batch.batch_sequence == sequence_ &&
                  events.empty(),
              L"Invalid timeline abort");
      return;
    }
    bool first = (batch.flags & MAUS_BATCH_FIRST) != 0,
         last = (batch.flags & MAUS_BATCH_LAST) != 0;
    bool append = (batch.flags & MAUS_BATCH_APPEND) != 0;
    require(!(first && active_) && !failed_, L"Timeline transaction busy",
            MAUS_E_BUSY);
    require(first ? batch.batch_sequence == sequence_ + 1 &&
                        batch.chunk_offset == 0
                  : active_ && batch.batch_sequence == sequence_ &&
                        batch.chunk_offset == consumed_ &&
                        batch.transaction_event_count == total_ &&
                        batch.source_event_count == source_count_ &&
                        batch.duration_ms == duration_ &&
                        append == append_ && capture == capture_ &&
                        (batch.flags & 48u) == targets_,
            L"Stale timeline transaction", MAUS_E_STALE);
    require(batch.chunk_offset <= batch.transaction_event_count &&
                events.size() <=
                    batch.transaction_event_count - batch.chunk_offset &&
                (!last || batch.chunk_offset + events.size() ==
                              batch.transaction_event_count),
            L"Invalid timeline count");
    const uint64_t cursor = first ? capture_watermark_ : last_index_ + 1;
    if (capture && append) {
      require(events.empty() || events.front().event_index == cursor,
              L"Capture source watermark gap");
      if (last)
        require(cursor <= batch.source_event_count &&
                    events.size() == batch.source_event_count - cursor,
                L"Capture source count mismatch");
    }
    bool previous = !first && has_last_;
    uint64_t index = last_index_, time = last_time_;
    for (const auto &event : events) {
      validate_event(event);
      require(event.event_index < batch.source_event_count &&
                  event.time_ms <= batch.duration_ms &&
                  (!previous ||
                   (event.event_index > index && event.time_ms >= time &&
                    (!(capture && append) || event.event_index == index + 1))),
              L"Invalid timeline event order");
      index = event.event_index;
      time = event.time_ms;
      previous = true;
    }
  }
