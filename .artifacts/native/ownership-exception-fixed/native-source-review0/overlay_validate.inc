    MausResult validate_batch(ViewIdentity identity,const MausEventBatchV1& batch,
        const MausVisibleEventV1* events,bool capture) const noexcept override {
        if(auto r=check_thread();r<0) return r;
        if(!configured_ || !pixels_ || identity!=identity_ || batch.edit_revision!=identity.edit_revision)
            return MAUS_E_STALE;
        const uint32_t targets=batch.flags&48u;
        const bool first=(batch.flags&MAUS_BATCH_FIRST)!=0,last=(batch.flags&MAUS_BATCH_LAST)!=0;
        const bool append=(batch.flags&MAUS_BATCH_APPEND)!=0;
        if(!(targets&MAUS_BATCH_OVERLAY) || batch.reserved || batch.events.reserved ||
            (batch.flags&~63u) || batch.events.count>MAUS_MAX_EVENT_BATCH ||
            batch.events.stride_bytes!=sizeof(MausVisibleEventV1) || (batch.events.count&&!events))
            return MAUS_E_ARGUMENT;
        if(batch.flags&MAUS_BATCH_ABORT)
            return !batch.events.count && (transaction_||failed_) && batch.batch_sequence==sequence_
                ? MAUS_OK : MAUS_E_ARGUMENT;
        if(first && transaction_) return MAUS_E_BUSY;
        if(failed_) return MAUS_E_BUSY;
        if(first ? batch.batch_sequence!=sequence_+1 || batch.chunk_offset!=0 :
            !transaction_ || batch.batch_sequence!=sequence_ || batch.chunk_offset!=consumed_ ||
            batch.transaction_event_count!=total_ || capture!=tx_capture_ ||
            batch.source_event_count!=source_count_ || batch.duration_ms!=duration_ ||
            append!=tx_append_ || targets!=tx_targets_) return MAUS_E_STALE;
        if(batch.chunk_offset>batch.transaction_event_count ||
            batch.events.count>batch.transaction_event_count-batch.chunk_offset ||
            (last && batch.chunk_offset+batch.events.count!=batch.transaction_event_count))
            return MAUS_E_ARGUMENT;
        const uint64_t cursor=first?capture_watermark_:last_index_+1;
        if(capture&&append && ((batch.events.count && events[0].event_index!=cursor) ||
            (last && (cursor>batch.source_event_count || batch.events.count!=batch.source_event_count-cursor)))) return MAUS_E_ARGUMENT;
        bool has_previous=!first && has_index_;
        uint64_t previous_index=last_index_,previous_time=last_time_;
        for(uint32_t i=0;i<batch.events.count;++i) {
            const auto& e=events[i];
            if(!valid_event(e) || e.event_index>=batch.source_event_count ||
                e.time_ms>batch.duration_ms || (i==0 && e.event_index!=batch.first_source_index) ||
                (has_previous && (e.event_index<=previous_index || e.time_ms<previous_time ||
                    (capture&&append && e.event_index!=previous_index+1)))) return MAUS_E_ARGUMENT;
            has_previous=true;previous_index=e.event_index;previous_time=e.time_ms;
        }
        return MAUS_OK;
    }
